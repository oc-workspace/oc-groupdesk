"""macOS vnode notifications: no idle database polling."""
import os,select,threading,time
from pathlib import Path
class FileChanges:
    def __init__(self,source,secrets):
        self.root=Path(source);self.secrets=Path(secrets);self.lock=threading.Lock()
        self.state={'mode':'kqueue','periodic_scan_seconds':None,'running':False,'watch_count':0,'event_batches':0,'syncs':0,'event_syncs':0,'retry_syncs':0,'manual_syncs':0,'last_reason':None,'backend_error':None}
        self.kq=select.kqueue();self.watches={};self.read_wake,self.write_wake=os.pipe()
        os.set_blocking(self.read_wake,False);os.set_blocking(self.write_wake,False)
        self.kq.control([select.kevent(self.read_wake,filter=select.KQ_FILTER_READ,flags=select.KQ_EV_ADD|select.KQ_EV_CLEAR)],0,0);self.refresh()
    def _update(self,**kw):
        with self.lock:self.state.update(kw)
    def snapshot(self):
        with self.lock:return dict(self.state)
    def refresh(self):
        folders=[self.root,self.root/'message',self.root/'contact',self.secrets]
        desired=set()
        try:
            for folder in folders:
                if folder.is_symlink() or not folder.is_dir():raise OSError('watch_directory_unavailable')
                desired.add(folder)
                if folder!=self.root:
                    desired.update(p for p in folder.iterdir() if not p.is_symlink() and p.is_file() and (p.name.endswith(('.db','.db-wal','.db-shm')) or p.name=='wechat-key.enc'))
            for fd,(path,identity) in list(self.watches.items()):
                try:st=path.stat();same=path in desired and (st.st_dev,st.st_ino)==identity
                except OSError:same=False
                if not same:os.close(fd);self.watches.pop(fd)
            current={p for p,_ in self.watches.values()}
            flags=select.KQ_NOTE_WRITE|select.KQ_NOTE_EXTEND|select.KQ_NOTE_ATTRIB|select.KQ_NOTE_RENAME|select.KQ_NOTE_DELETE|select.KQ_NOTE_REVOKE
            for path in desired-current:
                fd=os.open(path,os.O_EVTONLY|os.O_CLOEXEC|os.O_NOFOLLOW);st=os.fstat(fd)
                self.kq.control([select.kevent(fd,filter=select.KQ_FILTER_VNODE,flags=select.KQ_EV_ADD|select.KQ_EV_CLEAR,fflags=flags)],0,0)
                self.watches[fd]=(path,(st.st_dev,st.st_ino))
            self._update(watch_count=len(self.watches),backend_error=None)
        except OSError:self._update(backend_error='watch_directory_unavailable')
    def drain(self):
        events=self.kq.control(None,128,0)
        return self._decode(events)
    def _decode(self,events):
        reason=None
        for event in events:
            if event.ident==self.read_wake:
                try:os.read(self.read_wake,4096)
                except BlockingIOError:pass
                reason=reason or 'wake'
            elif event.ident in self.watches:
                reason='event'
                if event.fflags&(select.KQ_NOTE_RENAME|select.KQ_NOTE_DELETE|select.KQ_NOTE_REVOKE):reason='overflow'
        if reason in {'event','overflow'}:
            with self.lock:self.state['event_batches']+=1
        return reason
    def wait(self,timeout=None):
        while True:
            reason=self._decode(self.kq.control(None,128,timeout))
            if reason:return reason
            if timeout is not None:return 'retry'
    def wake(self):
        try:os.write(self.write_wake,b'x')
        except (BlockingIOError,OSError):pass
    def recorded(self,reason):
        with self.lock:
            self.state['syncs']+=1;self.state['last_reason']=reason
            key='event_syncs' if reason in {'event','overflow'} else 'retry_syncs' if reason=='retry' else 'manual_syncs' if reason=='manual' else None
            if key:self.state[key]+=1
    def tracking(self):
        s=self.snapshot();return s['running'] and s['watch_count']>=4 and s['backend_error'] is None
    def close(self):
        for fd in [*self.watches,self.read_wake,self.write_wake]:
            try:os.close(fd)
            except OSError:pass
        self.watches.clear();self.kq.close();self._update(running=False,watch_count=0)
