import base64
from types import SimpleNamespace

import httpx
import pytest
from qdrant_client import QdrantClient, models

from database.qdrant_store import QdrantStore
from generation.llm_client import ChatClient


def test_empty_old_collection_is_recreated_but_populated_collection_is_preserved(tmp_path):
    location = str(tmp_path / "qdrant")
    client = QdrantClient(path=location)
    for name in ("empty", "populated"):
        client.create_collection(name, vectors_config=models.VectorParams(size=1536, distance=models.Distance.COSINE))
    client.upsert("populated", [models.PointStruct(id=1, vector=[1.0] * 1536)])
    client.close()

    client = QdrantClient(path=location)
    store = QdrantStore(client=client, collection="empty")
    assert client.get_collection("empty").config.params.vectors.size == 384
    with pytest.raises(ValueError, match="contains vectors incompatible"):
        QdrantStore(client=client, collection="populated")
    assert client.count("populated").count == 1
    store.close()


def test_qwen_failure_falls_back_to_native_gemini_image_parts(monkeypatch):
    def unavailable(url, **kwargs):
        return httpx.Response(404, request=httpx.Request("POST", url))

    def generate(**kwargs):
        assert kwargs["config"].system_instruction == "Describe the figure."
        assert kwargs["config"].response_mime_type == "application/json"
        image = kwargs["contents"][0].parts[1].inline_data
        assert image.mime_type == "image/png"
        assert image.data == b"image"
        return SimpleNamespace(text='{"answer": "diagram"}')

    monkeypatch.setattr(httpx, "post", unavailable)
    client = ChatClient("", "gemini-3.8-flash", 1, "vision model",
                        router_url="https://example.test", router_key="fake", router_model="qwen")
    client._client = SimpleNamespace(models=SimpleNamespace(generate_content=generate))
    data = base64.b64encode(b"image").decode()
    result = client.complete([
        {"role": "system", "content": "Describe the figure."},
        {"role": "user", "content": [
            {"type": "text", "text": "What is shown?"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + data}},
        ]},
    ], json_mode=True)
    assert result == '{"answer": "diagram"}'
