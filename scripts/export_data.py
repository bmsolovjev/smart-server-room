"""Export real telemetry after running the three simulations. Standard library only."""
from pathlib import Path
from urllib.request import Request,urlopen
ROOT=Path(__file__).resolve().parents[1]
env=dict(x.split('=',1) for x in (ROOT/'.env').read_text(encoding='utf-8-sig').splitlines() if '=' in x and not x.startswith('#'))
for table in ('telemetry','events','commands','configurations'):
    req=Request(f'http://127.0.0.1:8000/export/{table}.csv',headers={'X-API-Key':env['SERVERROOM_API_KEY']})
    with urlopen(req,timeout=15) as response: data=response.read()
    p=ROOT/'data'/f'{table}.csv';p.write_bytes(data);print(p.name,len(data),'bytes')
