from fastapi.testclient import TestClient
from app.main import create_app

def test_api(tmp_path,monkeypatch):
    monkeypatch.setenv('SERVERROOM_API_KEY','test-key')
    with TestClient(create_app(tmp_path/'db',mqtt_enabled=False)) as client:
        h={'X-API-Key':'test-key'}
        assert client.get('/health').json()['backend']=='ok'
        assert client.get('/status').status_code==401
        assert client.get('/status',headers=h).status_code==200
        assert client.put('/mode',headers=h,json={'armed':False}).json()['armed'] is False
        assert client.put('/devices/climate/config',headers=h,json={'normal_interval_ms':5000,'alarm_interval_ms':2000,'threshold':28}).status_code==200
        assert client.put('/devices/climate/config',headers=h,json={'normal_interval_ms':2000,'alarm_interval_ms':5000,'threshold':28}).status_code==422
        assert client.get('/export/events.csv',headers=h).status_code==200
        assert 'serverroom_energy_kwh' in client.get('/metrics').text
