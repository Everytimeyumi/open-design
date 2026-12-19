import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile


TEST_FILE = Path(__file__).resolve().parents[3] / "backend-py/tests/test_production_continuation_e2e.py"
spec = importlib.util.spec_from_file_location("production_continuation_e2e", TEST_FILE)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

root = Path(tempfile.mkdtemp(prefix="opendesign-browser-e2e-"))
harness = module._Harness(root)
identity = {}


def emit(**payload):
    print(json.dumps({"ok": True, **payload}, ensure_ascii=False), flush=True)


try:
    harness.start(continuation_worker=False)
    harness.start_sidecar(continuation_worker=False, task_worker=False)
    emit(baseUrl=harness.base_url, proxyHeaders=harness.proxy_headers,
         mockBaseUrl=harness.mock_base_url, dataDir=str(harness.data_dir))
    for line in sys.stdin:
        command = json.loads(line)
        operation = command.get("op")
        if operation == "configure":
            module._configure_mock(harness, **command.get("options", {}))
            emit()
        elif operation == "setup":
            project = {
                "id": "production-test", "revision": 0, "title": "browser production e2e",
                "nodes": [{
                    "id": "original", "type": "image", "title": "雨夜街角首帧",
                    "position": {"x": 0, "y": 0}, "width": 256, "height": 256,
                    "metadata": {"prompt": "E2E_SUCCESS local lighthouse", "model": "local::mock-image",
                                 "count": "1", "status": "idle"},
                }],
                "connections": [],
            }
            response = harness.client.put(harness.base_url + "/api/canvas-projects/production-test",
                                          headers=harness.ui_headers, json={"project": project})
            assert response.status_code == 200, response.text
            response = harness.client.post(harness.base_url + "/api/assistant/sessions",
                                           headers=harness.ui_headers,
                                           json={"canvasId": "production-test", "title": "browser production"})
            assert response.status_code == 200, response.text
            identity = {"canvasId": "production-test", "nodeId": "original", "nodeIds": ["original"],
                        "sessionId": response.json()["data"]["sessionId"], "failGeneration": False}
            emit(identity=identity)
        elif operation == "attach":
            module._attach_task_to_canvas(harness, identity, command["taskId"])
            emit(task=module._task_row(harness, command["taskId"]))
        elif operation == "wait-task":
            emit(task=module._wait_task(harness, command["taskId"], command["status"], timeout=60))
        elif operation == "bind":
            module._bind_materialized_result(harness, identity, command["taskId"])
            emit()
        elif operation == "wait-continuation":
            emit(continuation=module._wait_continuation(harness, command["id"], timeout=60))
        elif operation == "history":
            emit(history=module._history(harness, identity))
        elif operation == "snapshot":
            emit(snapshot=module._mock_snapshot(harness), taskCount=module._task_count(harness, identity["canvasId"]))
        elif operation == "restart":
            harness.start_sidecar(continuation_worker=True, kill=True)
            emit(baseUrl=harness.base_url, proxyHeaders=harness.proxy_headers)
        elif operation == "stop":
            emit()
            break
        else:
            raise ValueError("unknown supervisor operation: " + str(operation))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc), "diagnostics": harness.diagnostics()}, ensure_ascii=False), flush=True)
    raise
finally:
    harness.close()
    shutil.rmtree(root, ignore_errors=True)
