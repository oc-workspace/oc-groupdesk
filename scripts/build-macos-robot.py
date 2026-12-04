"""Assemble a pinned Mac arm64 robot runtime at build time. Never runs on end-user installation."""
import argparse,hashlib,json,os,shutil,subprocess,tarfile
from pathlib import Path
def sha(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for c in iter(lambda:f.read(4*1024*1024),b''):h.update(c)
    return h.hexdigest()
def run(*args):subprocess.run(list(map(str,args)),check=True)
def main():
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--site-packages',type=Path,required=True);p.add_argument('--pip-report',type=Path,required=True);p.add_argument('--keeper-archive',type=Path,required=True);p.add_argument('--maibot-source',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if a.output.exists():raise ValueError('New output required')
    lock=json.loads((a.source/'integration/chatlog-reader/inputs.lock.json').read_text())
    if sha(a.keeper_archive)!=lock['upstream_archive_sha256']:raise ValueError('Keeper source checksum mismatch')
    upstream=json.loads((a.source/'integration/macos-robot/upstream.lock.json').read_text())
    expected=next(x['sha256'] for x in upstream['maibot']['files'] if x['file']==a.maibot_source.name)
    if sha(a.maibot_source)!=expected:raise ValueError('MaiBot source checksum mismatch')
    site=a.output/'site-packages';a.output.mkdir(parents=True)
    shutil.copytree(a.site_packages,site,ignore=shutil.ignore_patterns('__pycache__','*.pyc','bin','direct_url.json'))
    for f in (a.source/'integration/macos-robot/overlay').rglob('*.py'):shutil.copy2(f,site/f.relative_to(a.source/'integration/macos-robot/overlay'))
    sources=a.output/'corresponding-source';sources.mkdir()
    shutil.copy2(a.maibot_source,sources/a.maibot_source.name);shutil.copy2(a.keeper_archive,sources/a.keeper_archive.name)
    with tarfile.open(a.keeper_archive) as t:
        root=t.getmembers()[0].name.split('/')[0]
        for member in t.getmembers():
            if member.name.startswith(root+'/chatlog_keeper/'):
                member.name=member.name[len(root+'/'):]
                t.extract(member,site,filter='data')
        for member in t.getmembers():
            if member.name in {root+'/LICENSE',root+'/LICENSE.md',root+'/COPYING'}:
                with t.extractfile(member) as f:(sources/('CHATLOG-KEEPER-'+Path(member.name).name)).write_bytes(f.read())
    bin=a.output/'bin';bin.mkdir()
    base=a.source/'integration/local-collector/macos-gui'
    env=os.environ.copy();env['MACOSX_DEPLOYMENT_TARGET']='15.0'
    def compile(args):subprocess.run(list(map(str,args)),check=True,env=env)
    compile(['xcrun','swiftc','-parse-as-library','-O','-target','arm64-apple-macos15.0',base/'continuous/Capture.swift','-o',bin/'wechat-gui-capture'])
    compile(['xcrun','swiftc','-parse-as-library','-O','-target','arm64-apple-macos15.0','-D','GROUPDESK_ACCOUNT_GUARD',base/'continuous/SenderCapture.swift',base/'continuous/Send.swift',a.source/'integration/macos-robot/AccountGuard.swift','-o',bin/'wechat-gui-sender'])
    compile(['xcrun','swiftc','-parse-as-library','-O','-target','arm64-apple-macos15.0',base/'ReadProbe.swift','-o',bin/'wechat-read-probe'])
    compile(['xcrun','swiftc','-parse-as-library','-O','-target','arm64-apple-macos15.0',a.source/'integration/macos-robot/MacUI.swift',a.source/'integration/macos-robot/AccountGuard.swift','-o',bin/'wechat-ui-connect'])
    keeper=site/'chatlog_keeper/scripts'
    compile(['xcrun','clang','-O2','-Wall','-Wextra','-mmacosx-version-min=15.0',keeper/'macos_memory_scan.c','-o',keeper/'macos_memory_scan'])
    compile(['xcrun','clang','-dynamiclib','-O2','-mmacosx-version-min=15.0','-Wl,-install_name,@rpath/macos_wechat_key_capture.dylib',keeper/'macos_wechat_key_capture.c','-o',keeper/'macos_wechat_key_capture.dylib'])
    for folder in [bin,site]:
        for f in folder.rglob('*'):
            if f.is_symlink():raise ValueError('Unexpected runtime symlink')
            if not f.is_file():continue
            data=f.open('rb').read(4)
            if data in [b'\xcf\xfa\xed\xfe',b'\xca\xfe\xba\xbe',b'\xfe\xed\xfa\xcf',b'\xbe\xba\xfe\xca']:
                # Helpers are copied and entitlement-signed in the account-private cache by the upstream verifier.
                run('codesign','--force','--sign','-',f)
    requirements=json.loads(a.pip_report.read_text())
    packages=[]
    for item in requirements['install']:
        d=item['download_info'];url=d['url']
        if url.startswith('file:'):url=next(x['url'] for x in upstream['maibot']['files'] if x['file'].endswith('.whl'))
        packages.append({'name':item['metadata']['name'],'version':item['metadata']['version'],'url':url,'sha256':d['archive_info']['hashes']['sha256']})
    report={'format':1,'platform':'darwin/arm64','minimum_macos':'15.0','maibot_version':'1.3.18','keeper_commit':lock['upstream_commit'],'private_data_included':False,'runtime_download_required':False,'native_account_guard_contract':1,'packages':packages}
    (a.output/'ROBOT-MANIFEST.json').write_text(json.dumps(report,indent=2)+'\n')
    (a.output/'SHA256SUMS').write_text(''.join(sha(f)+'  '+str(f.relative_to(a.output))+'\n' for f in sorted(a.output.rglob('*')) if f.is_file() and f.name!='SHA256SUMS'))
    print(json.dumps({'status':'prepared','packages':len(packages),'runtime_download_required':False}))
if __name__=='__main__':main()
