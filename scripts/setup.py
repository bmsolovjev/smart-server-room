"""Generate private .env and the three main.py files (run again after editing templates)."""
from pathlib import Path
import secrets
ROOT=Path(__file__).resolve().parents[1]
env=ROOT/'.env'
if not env.exists():
    content=(ROOT/'.env.example').read_text(encoding='utf-8')
    env.write_text('\n'.join(x.replace('GENERATE',secrets.token_hex(18)) if x.endswith('=GENERATE') else x for x in content.splitlines())+'\n',encoding='utf-8')
values=dict(x.split('=',1) for x in env.read_text(encoding='utf-8-sig').splitlines() if '=' in x and not x.startswith('#'))
for device in ('climate','power','security'):
    folder=ROOT/'wokwi'/device
    code=(ROOT/'wokwi'/'device.py.template').read_text(encoding='utf-8')
    code=code.replace('"DEVICE_PLACEHOLDER"',repr(device)).replace('"PASSWORD_PLACEHOLDER"',repr(values[device.upper()+'_PASSWORD']))
    (folder/'main.py').write_text(code,encoding='utf-8')
    print(device,'main.py ready')
print('Configuration: .env (do not publish)')
