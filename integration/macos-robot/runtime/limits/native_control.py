"""Ephemeral account pause; never changes saved group settings or manual lifecycle state."""
import time
def control(bridge,saved):
    session=bridge.agent.account_session()
    generation=session.get('generation') if session.get('ready') else None
    old=getattr(bridge,'_native_generation',None)
    if generation is None:
        if not getattr(bridge,'_native_paused',False):
            bridge.policy.halt()
            bridge._native_paused=True
        bridge._native_generation=None
        return {'enabled':False,'send_enabled':False}
    if not saved.get('enabled'):
        return saved
    if generation!=old:
        bridge.policy.halt()
        bridge._native_paused=True
        if time.monotonic()-getattr(bridge,'_native_reset_at',-10)<1:
            return {'enabled':False,'send_enabled':False}
        bridge._native_reset_at=time.monotonic()
        try:bridge.agent.reset_live_cursors([int(g['chat_id']) for g in bridge.agent.config['groups']])
        except Exception:return {'enabled':False,'send_enabled':False}
        bridge._native_generation=generation
    bridge._native_paused=False
    return saved
