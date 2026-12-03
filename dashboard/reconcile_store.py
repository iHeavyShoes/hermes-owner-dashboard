"""Shared append-only reconciliation outbox. No source-system writes here."""
from __future__ import annotations
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


@contextmanager
def process_lock(path):
    """OS-held lock, released on process death. Never remove a peer's lock file."""
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('a+b') as f:
        if f.tell()==0: f.write(b'0'); f.flush()
        f.seek(0)
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        try: yield
        finally:
            f.seek(0)
            if os.name=='nt': msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
            else: fcntl.flock(f.fileno(),fcntl.LOCK_UN)


class Journal:
    def __init__(self,path,read_only=False):
        self.path=Path(path); self.read_only=read_only
        if not read_only:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            with closing(sqlite3.connect(self.path,timeout=30)) as db, db:
                db.executescript('''CREATE TABLE IF NOT EXISTS events(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, event_key TEXT UNIQUE NOT NULL,
                    kind TEXT NOT NULL, at REAL NOT NULL, payload TEXT NOT NULL);
                    CREATE TRIGGER IF NOT EXISTS no_update BEFORE UPDATE ON events
                    BEGIN SELECT RAISE(ABORT,'append only'); END;
                    CREATE TRIGGER IF NOT EXISTS no_delete BEFORE DELETE ON events
                    BEGIN SELECT RAISE(ABORT,'append only'); END;''')

    def events(self):
        if not self.path.exists(): return []
        with closing(sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=30)) as db:
            return [dict(seq=seq,key=key,kind=kind,at=at,**json.loads(payload))
                    for seq,key,kind,at,payload in db.execute('SELECT * FROM events ORDER BY seq')]

    def append(self,key,kind,payload,*,now):
        if self.read_only: raise RuntimeError('read only journal')
        with closing(sqlite3.connect(self.path,timeout=30)) as db, db:
            db.execute('INSERT OR IGNORE INTO events(event_key,kind,at,payload) VALUES(?,?,?,?)',
                       (key,kind,now,canonical(payload)))

    def stage(self,candidate,*,now):
        identity=[candidate.get(k) for k in ('profile','session_id','message_id','action','item_id','change')]
        if candidate['action']=='new': identity=['new',candidate['before']['kind'],candidate['before']['title'].strip().casefold()]
        if candidate['action']=='update':
            identity=['update',candidate.get('item_id'),candidate.get('change'),candidate['before'].get('fingerprint')]
        op='jd:'+digest(identity)
        events=self.events()
        # Existing close pending/applied for the same item is already owned. Do
        # not produce another card from a repeated statement in a second session.
        undone={e['original'] for e in events if e['kind']=='request' and e['operation']['action']=='undo'}
        for e in events:
            if e['kind']!='request' or e['operation']['action']!='close': continue
            if candidate['action']=='close' and e['operation']['item_id']==candidate.get('item_id') and e['op'] not in undone:
                return e['op']
        inverse=dict(candidate,action='undo',forward_action=candidate['action'])
        self.append(op,'request',{'op':op,'operation':candidate,'inverse':inverse,'original':None},now=now)
        return op

    def advance(self,cursors,*,now):
        self.append('cursor:'+digest(cursors),'cursor',{'cursors':cursors},now=now)

    def cursors(self):
        result={}
        for e in self.events():
            if e['kind']=='cursor':
                for k,v in e['cursors'].items(): result[k]=max(result.get(k,0),v)
        return result

    def flush(self,send,*,now):
        # Caller holds process_lock across stage/flush/cursor. Retrying a
        # crash-after-create uses the same owner card idempotency key.
        events=self.events(); sent={e['op']:e['card_id'] for e in events if e['kind']=='sent'}
        for e in events:
            if e['kind']!='request' or e['op'] in sent: continue
            parent=sent.get(e['original']) if e.get('original') else None
            parents=[parent] if isinstance(parent,str) and parent.startswith('t_') else []
            cid=send(e['operation'],e['op'],parents)
            if not isinstance(cid,str) or not cid.startswith('t_'): raise ValueError('invalid owner receipt')
            self.append(e['op']+':sent','sent',{'op':e['op'],'card_id':cid},now=now)
            sent[e['op']]=cid

    # ---- 0.5.1: purpose sweeps and manual closures ---------------------------------
    def sweep_state(self):
        sweeps=[e for e in self.events() if e['kind']=='sweep']
        return sweeps[-1] if sweeps else None

    def sweep_done(self,fingerprint,stats,*,now):
        self.append('sweep:%s:%d'%(fingerprint[:12],int(now)),'sweep',{'fingerprint':fingerprint,'stats':stats},now=now)

    def purpose_blocked_ids(self):
        """Items that ever had a close request. A closure the owner undid is never re-closed by inference."""
        return {e['operation'].get('item_id') for e in self.events()
                if e['kind']=='request' and e['operation']['action']=='close' and e['operation'].get('item_id')}

    def record_manual(self,before,reason,by,*,now,card_id=None):
        """A closure somebody already performed by hand: same journal, same strip, same undo.

        Nothing is sent: the work is done. Undo later routes to the owner like any other closure.
        """
        if self.read_only: raise RuntimeError('read only journal')
        events=self.events()
        undone={e['original'] for e in events if e['kind']=='request' and e['operation']['action']=='undo'}
        ident=before.get('item_id') or ('manual:'+before['kind']+':'+before['title'].strip().casefold())
        for e in events:
            if e['kind']!='request' or e['operation']['action']!='close' or e['op'] in undone: continue
            c=e['operation']; other=c.get('item_id') or ('manual:'+c['before']['kind']+':'+c['before']['title'].strip().casefold())
            if other==ident and now-e['at']<=48*3600: return e['op']
        operation={'action':'close','basis':'manual','by':by,'profile':by,'session_id':card_id or 'manual','message_id':0,
                   'quote':reason,'item_id':before.get('item_id'),'reason':reason,'before':before,'change':{},'timestamp':now}
        op='jd:'+digest(['manual',ident,by,int(now*1000)])
        inverse=dict(operation,action='undo',forward_action='close')
        self.append(op,'request',{'op':op,'operation':operation,'inverse':inverse,'original':None},now=now)
        self.append(op+':sent','sent',{'op':op,'card_id':card_id},now=now)
        self.append(op+':applied','applied',{'op':op},now=now)
        return op

    def undo(self,op,*,now):
        events=self.events()
        original=next((e for e in events if e['kind']=='request' and e['op']==op),None)
        if original is None or original['operation']['action']=='undo': raise KeyError(op)
        if now-original['at']>48*3600: raise ValueError('undo window expired')
        operation=dict(original['operation'],action='undo',forward_action=original['operation']['action'])
        undo=op+':undo'
        self.append(undo,'request',{'op':undo,'original':op,'operation':operation},now=now)
        return undo

    def applied(self,op,*,now):
        self.append(op+':applied','applied',{'op':op},now=now)

    def recent(self,*,now):
        events=self.events()
        sent={e['op']:e['card_id'] for e in events if e['kind']=='sent'}
        applied={e['op'] for e in events if e['kind']=='applied'}
        undone={e['original'] for e in events if e['kind']=='request' and e['operation']['action']=='undo'}
        out=[]
        for e in reversed(events):
            if e['kind']!='request' or e['operation']['action']!='close' or e['op'] in undone or now-e['at']>48*3600: continue
            c=e['operation']
            out.append({'op':e['op'],'at':e['at'],'title':c['before']['title'],
                        'quote':c['quote'],'session_id':c['session_id'],'profile':c['profile'],
                        'item_id':c['item_id'],'basis':c.get('basis','explicit'),'reason':c.get('reason',''),
                        'by':c.get('by'),'merged_into':c.get('merged_into'),'merged_title':c.get('merged_title'),'evidence':c.get('evidence'),
                        'status':'applied' if e['op'] in applied else 'waiting' if e['op'] in sent else 'queued',
                        'card_id':sent.get(e['op'])})
        return out
