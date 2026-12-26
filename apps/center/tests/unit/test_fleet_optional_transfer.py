from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.fleet import transfer


@pytest.mark.asyncio
async def test_network_send_has_no_session_and_progress_waits_for_ack(monkeypatch):
    opened=[]
    ack=[]
    class Session:
        async def __aenter__(self):
            opened.append(1)
            return self
        async def __aexit__(self,*_):
            opened.pop()
    monkeypatch.setattr(transfer,"session_factory",lambda:Session)
    work=transfer.Work(uuid4(),uuid4(),1,{"revision":7},None)
    monkeypatch.setattr(transfer,"fetch_one",AsyncMock(return_value={"id":work.trust,"peer_endpoint":"https://example.invalid",
        "peer_tls_fingerprint":"fixture","encrypted_token":b"synthetic","key_version":1}))
    frame=SimpleNamespace(model_dump=lambda **_:{"fields":[]})
    async def prepare(*_):
        assert opened==[1]
        return frame,("fence","next")
    monkeypatch.setattr(transfer.models,"prepare_page",prepare)
    monkeypatch.setattr(transfer.models,"confirm_page",ack.append)
    monkeypatch.setattr(transfer,"decrypt_secret",lambda *_:"test")
    monkeypatch.setattr(transfer,"get_settings",lambda:SimpleNamespace(data_key="fixture"))
    statuses=iter([503,200])
    async def send(*args,**kwargs):
        assert opened==[]
        return next(statuses),{},None
    monkeypatch.setattr(transfer,"fetch_peer_json",send)
    await transfer.dispatch(work,"model")
    assert not ack
    await transfer.dispatch(work,"model")
    assert ack==[("fence","next")]
    expired=transfer.Work(uuid4(),uuid4(),1,{"revision":7},None,scheduled=monotonic()-60)
    await transfer.dispatch(expired,"model")
    assert len(ack)==1
