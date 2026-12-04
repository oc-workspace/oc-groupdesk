"""Pause the bound database Reader on account switches; recover only with its cached key."""
import importlib.util,json,socket,subprocess,threading,time,uuid
from pathlib import Path
from chatlog_reader.engine import Engine
import account_session as session

class NativeEngine(Engine):
    def __init__(self,configuration,*,directory,**kwargs):
        self.directory=Path(directory)
        self.native=json.loads((self.directory/'native.json').read_text())
        if configuration['account']!=self.native.get('account') or configuration['groups']!=self.native.get('groups') or Path(kwargs['source']).resolve()!=Path(self.native['data_root']).resolve():raise ValueError('native_reader_binding_mismatch')
        super().__init__(configuration,**kwargs)
        self.identity=None;self.observed_since=0;self.generation=uuid.uuid4().hex
        self.session_ready=False;self.last_reason=None;self.monitor_thread=None
        self.desired=None;self.attempted=None;self.process_module=None;self.proven_model=None;self.model_started_at=0
        self.publish('checking','checking_account')

    def publish(self,state,reason,**extra):
        value={'contract':1,'binding':session.binding(self.native),'state':state,'reason':reason,
            'ready':state=='ready','generation':self.generation,'checked_at':time.time(),**extra}
        session.atomic(self.directory/'account-session.json',value)
        return value

    def enabled(self):
        try:return json.loads((self.directory/'run-intent.json').read_text()).get('enabled') is True
        except (OSError,ValueError):return False

    def component(self,resume):
        # Fixed program entry, same account-private directory, exact PID ownership checks.
        m=self.installer()
        if resume:m.resume_model(self.directory)
        else:m.stop_component(self.directory,'maibot')

    def installer(self):
        if self.process_module is None:
            path=Path(__file__).resolve().parents[2]/'installer.py'
            spec=importlib.util.spec_from_file_location('native_session_processes',path)
            self.process_module=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.process_module)
        return self.process_module

    def model_status(self):
        try:
            record=json.loads((self.directory/'run/maibot.json').read_text());m=self.installer()
            if not m.owned_process(self.directory,'maibot',record.get('pid')):return False
            identity=(record['pid'],record.get('started_at'))
            if self.proven_model==identity:return True
            with socket.create_connection(('127.0.0.1',self.native['ports']['ws']),timeout=.3):pass
            self.proven_model=identity;return True
        except OSError:return None
        except Exception:return False

    def publish_connection(self,current):
        state=self.model_status()
        if state is True:self.publish('ready','connected',pid=current['pid'],started=current['started'])
        elif state is None and time.monotonic()-self.model_started_at<60:self.publish('checking','component_starting',pid=current['pid'],started=current['started'])
        else:self.pause('component_restart_required')

    def pause(self,reason):
        if reason=='not_bound':reason='account_unconfirmed'
        if reason in {'account_unconfirmed','account_check_failed','checking_account','other_account','login_required','multiple_wechat','multiple_accounts'}:self.attempted=None
        changed=self.session_ready or self.last_reason!=reason
        self.session_ready=False;self.last_reason=reason;self.proven_model=None
        self.key=None;self.key_stamp=None;self.last_success=0;self.last_error=reason
        self.signatures.clear();self.contacts={};self.identifiers=set()
        if changed:
            self.generation=uuid.uuid4().hex
            self.publish('paused',reason)
            try:self.component(False)
            except Exception:self.publish('paused','component_stop_required')
        else:self.publish('paused',reason)

    def desktop_status(self):
        try:
            p=subprocess.run([self.native['sender'],'doctor'],capture_output=True,text=True,timeout=12)
            d=json.loads(p.stdout.splitlines()[-1])
            if p.returncode:return 'sender_check_failed'
            if not d.get('accessibility') or not d.get('screen_recording'):return 'system_permission_required'
            if d.get('screen_locked'):return 'desktop_locked'
            return None if d.get('wechat_running') else 'account_unconfirmed'
        except Exception:return 'sender_check_failed'

    def observe(self):
        current=session.inspect(self.native)
        if current.get('state')!='original_account':
            self.identity=None;self.observed_since=0;self.attempted=None
            self.pause(current['state']);return None
        attention=self.directory/'sender-attention.json'
        if attention.exists():
            self.attempted=None
            try:reason=json.loads(attention.read_text()).get('reason')
            except Exception:reason=None
            self.pause(reason if reason in {'send_review_required','draft_review_required'} else 'send_review_required');return None
        desktop=self.desktop_status()
        if desktop:
            self.attempted=None;self.pause(desktop);return None
        identity=(current['pid'],current['started'])
        if identity!=self.identity:
            self.pause('checking_account')
            self.identity=identity;self.observed_since=time.monotonic()
            return None
        if time.monotonic()-self.observed_since<1:return None
        return current

    def sync(self):
        with self.lock:
            if not self.enabled():self.pause('components_stopped');return
            current=self.observe()
            if current is None:return
            recovering=not self.session_ready
            if recovering:
                # Force a cached-key HMAC check at every login/process change. No extraction.
                self.key=None;self.key_stamp=None;self.signatures.clear()
                self.publish('checking','verifying_original_account')
            super().sync()
            if self.last_error:
                reason={'awaiting_key':'reading_setup_required','key_invalid':'reading_setup_required',
                    'group_mapping_ambiguous':'group_changed','group_name_changed_or_ambiguous':'group_changed','self_identity_changed':'account_unconfirmed'}.get(self.last_error,'reading_check_failed')
                self.pause(reason);return
            after=session.inspect(self.native)
            if after!=current:self.pause('account_unconfirmed');return
            self.session_ready=True;self.last_reason=None
            self.publish('ready','connected',pid=current['pid'],started=current['started'])
            if recovering:
                try:
                    self.model_started_at=time.monotonic();self.component(True)
                except Exception as exc:self.pause('license_confirmation_required' if str(exc)=='license_confirmation_required' else 'component_restart_required');return
            self.publish_connection(current)

    def status(self):
        with self.lock:
            current=session.inspect(self.native)
            value=session.lease(self.directory,self.native)
            matched=(current.get('state')=='original_account' and current.get('pid')==value.get('pid') and current.get('started')==value.get('started'))
            if not matched or not self.enabled():
                if self.session_ready:self.pause('checking_account' if current.get('state')=='original_account' else current.get('state','account_unconfirmed'))
                return {'ok':False,'source':'chatlog-keeper','state':current.get('state','checking'),'contract':1,'counts':{},'account_session':session.lease(self.directory,self.native)}
            result=super().status()
            result['ok']=bool(result['ok'] and self.session_ready and value.get('ready'))
            if not result['ok']:result['state']=value.get('reason','checking');result['counts']={}
            result['account_session']=value
            return result

    def decrypt(self,source,output):
        if session.inspect(self.native).get('state')!='original_account':raise RuntimeError('account_unconfirmed')
        # Engine's source is permanently rooted in the originally authorized account.
        try:Path(source).relative_to(self.source)
        except ValueError:raise RuntimeError('account_unconfirmed')
        return super().decrypt(source,output)

    def monitor_tick(self,wake):
        with self.lock:
            if not self.enabled():self.pause('components_stopped');return
            current=self.observe()
            if current is None:return
            if self.session_ready:self.publish_connection(current);return
            try:
                st=(self.directory/'reader/secrets/wechat-key.enc').stat();stamp=(st.st_mtime_ns,st.st_size)
            except OSError:stamp=None
            intent=(self.directory/'run-intent.json').stat().st_mtime_ns
            attempt=(self.identity,stamp,intent)
            if attempt!=self.attempted:self.attempted=attempt;wake()

    def start_session_monitor(self,stop,wake):
        def run():
            while not stop.is_set():
                try:self.monitor_tick(wake)
                except Exception:
                    with self.lock:self.pause('account_check_failed')
                stop.wait(2)
        self.monitor_thread=threading.Thread(target=run,daemon=True);self.monitor_thread.start()

    def close_session_monitor(self):
        if self.monitor_thread:self.monitor_thread.join(timeout=15)
        with self.lock:self.pause('components_stopped')
