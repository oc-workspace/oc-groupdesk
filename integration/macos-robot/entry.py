"""Fixed entry points using the App's Python; never installs or downloads at runtime."""
from pathlib import Path
import argparse,json,os,runpy,sys
BUNDLE=Path(__file__).resolve().parents[2]
runtime=BUNDLE/'runtime/robot'
for path in [runtime/'site-packages',BUNDLE/'integration/macos-robot/runtime/limits',BUNDLE/'integration/local-collector/macos-gui/continuous',BUNDLE/'integration/chatlog-reader']:
    sys.path.insert(0,str(path))
os.environ['PYTHONPATH']=os.pathsep.join(str(p) for p in [BUNDLE/'integration/macos-robot/runtime/limits',BUNDLE/'integration/chatlog-reader',runtime/'site-packages'])
os.environ['PYTHONNOUSERSITE']='1';os.environ['PYTHONSAFEPATH']='1'
os.environ['PYTHONDONTWRITEBYTECODE']='1';sys.dont_write_bytecode=True
parser=argparse.ArgumentParser();parser.add_argument('mode',choices=['init','maibot','bridge','reader','keeper']);parser.add_argument('--directory',required=True);args,extra=parser.parse_known_args()
root=Path(args.directory).resolve();os.environ['MAIBOT_INSTANCE_DIR']=str(root/'maibot');os.environ['CHATLOG_KEEPER_DATA_DIR']=str(root/'reader/keeper-private')
if args.mode=='init':
    from src.cli.tool import main
    raise SystemExit(main(['init','--directory',str(root/'maibot')]))
if args.mode=='maibot':
    os.chdir(root/'maibot');sys.argv=['maibot','run']
    from src.cli.tool import main
    raise SystemExit(main(['run','--directory',str(root/'maibot')]))
if args.mode=='bridge':
    os.environ.update(json.loads((root/'process-env.json').read_text()));os.chdir(root)
    runpy.run_path(str(BUNDLE/'integration/macos-robot/runtime/bridge/app.py'),run_name='__main__')
elif args.mode=='reader':
    from chatlog_reader.engine import config
    from native_reader import NativeEngine
    from chatlog_reader.server import serve
    cfg=json.loads((root/'native.json').read_text());engine=NativeEngine(config(root/'reader/reader.json'),directory=root,source=cfg['data_root'],state=root/'reader/state',secrets=root/'reader/secrets')
    serve(engine,(root/'reader/client/api-token').read_text().strip(),host='127.0.0.1',port=cfg['ports']['reader'])
elif args.mode=='keeper':
    from chatlog_keeper.cli import main
    raise SystemExit(main(extra))
