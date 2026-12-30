from fastapi.testclient import TestClient
from app.main import app

client=TestClient(app)

def test_health_and_mock_completion():
    assert client.get('/api/health').json()['status']=='ok'
    response=client.post('/api/complete',json={'prompt':'Explain retries','mock':True})
    assert response.status_code==200
    assert response.json()['model']=='gpt-4o-mini'
    assert 'Mock mode response' in response.json()['text']

def test_live_request_without_key_is_clear(monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    response=client.post('/api/complete',json={'prompt':'Explain retries','mock':False})
    assert response.status_code==503
    assert 'OPENAI_API_KEY is not configured' in response.json()['detail']

def test_experiment_returns_ten_rows():
    response=client.post('/api/experiment',json={'prompt':'ignored','mock':True})
    assert response.status_code==200
    assert len(response.json()['results'])==10

def test_stream_mock_emits_chunks():
    response=client.post('/api/stream',json={'prompt':'hello stream','mock':True})
    assert response.status_code==200
    assert '"type": "chunk"' in response.text
    assert '"type": "done"' in response.text
