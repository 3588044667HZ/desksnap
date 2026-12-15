from __future__ import annotations

import json
import sys
from typing import Any


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    backend: Any = None
    try:
        if not args:
            raise RuntimeError("缺少调用参数")
        payload = json.loads(args[0])
        from .backends.base import ElementDescriptor
        from .backends.windows_uia import WindowsUiaBackend

        backend = WindowsUiaBackend()
        desc_payload = payload.get("descriptor") or {}
        descriptor = ElementDescriptor(
            process_id=int(desc_payload.get("process_id", 0) or 0),
            control_type=str(desc_payload.get("control_type", "") or ""),
            automation_id=str(desc_payload.get("automation_id", "") or ""),
            class_name=str(desc_payload.get("class_name", "") or ""),
            name=str(desc_payload.get("name", "") or ""),
            framework_id=str(desc_payload.get("framework_id", "") or ""),
        )
        window_id = int(payload.get("window_id", 0) or 0)
        path = tuple(int(item) for item in (payload.get("path") or []))
        element = None
        try:
            element = backend.find_by_descriptor(window_id, descriptor, path)
        except Exception:
            element = None
        runtime_id = payload.get("runtime_id") or []
        if element is None and runtime_id:
            element = backend.find_by_runtime_id(
                window_id, tuple(int(item) for item in runtime_id)
            )
        if element is None:
            raise RuntimeError("未找到目标元素（控件可能已变化）")
        backend.invoke_direct(element, str(payload.get("action") or "invoke"))
        print(json.dumps({"ok": True}, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 1
    finally:
        if backend is not None:
            try:
                backend.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
