from datasheet_parser import tasks


def test_worker_pipeline_is_reused_per_process(monkeypatch):
    created = []
    monkeypatch.setattr(tasks, "Pipeline", lambda: created.append(object()) or created[-1])
    tasks.worker_pipeline.cache_clear()
    try:
        first = tasks.worker_pipeline()
        second = tasks.worker_pipeline()
    finally:
        tasks.worker_pipeline.cache_clear()
    assert first is second
    assert len(created) == 1


def test_publish_deduplicates_and_releases_marker_on_failure(monkeypatch):
    markers = set()

    class Broker:
        def set(self, key, value, nx, ex):
            if key in markers:
                return False
            markers.add(key)
            return True

        def delete(self, key):
            markers.discard(key)

    sent = []
    monkeypatch.setattr(tasks, "broker", Broker())
    monkeypatch.setattr(tasks.process, "apply_async", lambda **kw: sent.append(kw))
    tasks.enqueue("job")
    tasks.enqueue("job")
    assert len(sent) == 1
    markers.clear()

    def failure(**kwargs):
        raise ConnectionError("broker unavailable")

    monkeypatch.setattr(tasks.process, "apply_async", failure)
    try:
        tasks.enqueue("job")
    except ConnectionError:
        pass
    else:
        raise AssertionError("Expected publish failure")
    assert not markers
