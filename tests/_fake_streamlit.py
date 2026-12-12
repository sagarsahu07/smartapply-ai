"""A scriptable fake of the `streamlit` module, so the real pages in views/*.py can be executed in tests.

What it models (enough to drive the real page scripts):
  * st.session_state (dict with attribute access), st.query_params
  * keyed widgets: the value is read from session_state[key], so a test "types" with app.set(key, value)
  * buttons: app.run(page, clicks=[key]) makes those buttons return True once; on_click callbacks run
    BEFORE the page script, exactly as Streamlit does
  * st.stop() / st.rerun() / st.switch_page() (the run is cut short; reruns are replayed up to a limit)
  * everything shown (markdown, captions, notices, toasts, errors, ...) is collected as text in app.text

What it is NOT: a browser. Layout, CSS, JavaScript and real widget behaviour are not exercised.
Any Streamlit function the fake does not know about is recorded and ignored, never silently "succeeds"
for something that returns data a page depends on.
"""

from __future__ import annotations

import contextlib
import html
import runpy
import sys
import types
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

_TEXT_FUNCS = {
    "markdown", "caption", "write", "text", "error", "warning", "success", "info", "toast",
    "subheader", "header", "title", "code", "exception",
}


class StopScript(BaseException):
    """st.stop() / st.switch_page(): the rest of the page script does not run."""


class RerunScript(BaseException):
    """st.rerun()."""


class FakeUpload:
    """Stands in for the object st.file_uploader returns."""

    def __init__(self, name: str, data: bytes) -> None:
        self.name = name
        self._data = data
        self.size = len(data)
        self.type = "application/pdf"

    def getvalue(self) -> bytes:
        return self._data

    def read(self) -> bytes:
        return self._data


class _QueryParams(dict):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.cleared = False

    def clear(self) -> None:
        self.cleared = True
        super().clear()


class _SessionState(dict):
    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


class _Container:
    """Context manager / container: every st.* call made on it is forwarded to the fake module."""

    def __init__(self, fake: "FakeStreamlit") -> None:
        self._fake = fake

    def __enter__(self) -> "_Container":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fake, name)

    def __iter__(self):  # e.g. `a, b = st.tabs(...)` is handled by returning lists; this is for odd uses
        return iter(())


class FakeStreamlit(types.ModuleType):
    def __init__(self) -> None:
        super().__init__("streamlit")
        self.session_state = _SessionState()
        self.query_params = _QueryParams()
        self.options: dict[str, Any] = {}
        self.output: list[str] = []
        self.calls: list[tuple[str, tuple, dict]] = []
        self.pressed: set[str] = set()
        self.switched_to: str | None = None
        self._registry: dict[str, tuple] = {}
        self._new_registry: dict[str, tuple] = {}
        self.sidebar = _Container(self)

    # -------------------------------------------------------------- helpers

    def _record(self, name: str, args: tuple, kwargs: dict) -> None:
        self.calls.append((name, args, kwargs))
        if name in _TEXT_FUNCS:
            for value in args[:1]:
                self.output.append(str(value))
            for key in ("body", "message"):
                if key in kwargs:
                    self.output.append(str(kwargs[key]))

    def _widget(self, name: str, args: tuple, kwargs: dict, default: Any, label_index: int = 0) -> Any:
        self._record(name, args, kwargs)
        label = args[label_index] if len(args) > label_index else kwargs.get("label", "")
        key = kwargs.get("key") or str(label)
        if key in self.session_state:
            return self.session_state[key]
        self.session_state[key] = default
        return default

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)

        def generic(*args: Any, **kwargs: Any) -> _Container:
            self._record(name, args, kwargs)
            return _Container(self)

        return generic

    # ------------------------------------------------------------ run control

    def stop(self) -> None:
        raise StopScript()

    def rerun(self, *args: Any, **kwargs: Any) -> None:
        raise RerunScript()

    def switch_page(self, page: Any) -> None:
        self.switched_to = str(getattr(page, "path", page))
        raise StopScript()

    # -------------------------------------------------------------- layout

    def columns(self, spec: Any = 1, **kwargs: Any) -> list[_Container]:
        self._record("columns", (spec,), kwargs)
        count = spec if isinstance(spec, int) else len(spec)
        return [_Container(self) for _ in range(count)]

    def tabs(self, labels: list[str], **kwargs: Any) -> list[_Container]:
        self._record("tabs", (labels,), kwargs)
        return [_Container(self) for _ in labels]

    def expander(self, *args: Any, **kwargs: Any) -> _Container:
        self._record("expander", args, kwargs)
        return _Container(self)

    popover = container = form = spinner = status = empty = expander

    # ------------------------------------------------------------ widgets

    def text_input(self, *args: Any, **kwargs: Any) -> str:
        return self._widget("text_input", args, kwargs, kwargs.get("value", ""))

    def text_area(self, *args: Any, **kwargs: Any) -> str:
        return self._widget("text_area", args, kwargs, kwargs.get("value", ""))

    def checkbox(self, *args: Any, **kwargs: Any) -> bool:
        return self._widget("checkbox", args, kwargs, kwargs.get("value", False))

    toggle = checkbox

    def number_input(self, *args: Any, **kwargs: Any) -> Any:
        return self._widget("number_input", args, kwargs, kwargs.get("value", 0))

    def _choice(self, name: str, args: tuple, kwargs: dict) -> Any:
        options = list(args[1]) if len(args) > 1 else list(kwargs.get("options", []))
        index = kwargs.get("index", 0)
        default = options[index] if options and index is not None and 0 <= index < len(options) else None
        return self._widget(name, args, kwargs, default)

    def selectbox(self, *args: Any, **kwargs: Any) -> Any:
        return self._choice("selectbox", args, kwargs)

    def radio(self, *args: Any, **kwargs: Any) -> Any:
        return self._choice("radio", args, kwargs)

    def pills(self, *args: Any, **kwargs: Any) -> Any:
        return self._widget("pills", args, kwargs, kwargs.get("default"))

    def multiselect(self, *args: Any, **kwargs: Any) -> list:
        return list(self._widget("multiselect", args, kwargs, list(kwargs.get("default") or [])))

    def file_uploader(self, *args: Any, **kwargs: Any) -> Any:
        return self._widget("file_uploader", args, kwargs, None)

    def _button(self, name: str, args: tuple, kwargs: dict) -> bool:
        self._record(name, args, kwargs)
        label = args[0] if args else kwargs.get("label", "")
        key = kwargs.get("key") or str(label)
        callback = kwargs.get("on_click")
        self._new_registry[key] = (callback, tuple(kwargs.get("args") or ()), dict(kwargs.get("kwargs") or {}))
        if kwargs.get("disabled"):
            return False
        return key in self.pressed

    def button(self, *args: Any, **kwargs: Any) -> bool:
        return self._button("button", args, kwargs)

    def form_submit_button(self, *args: Any, **kwargs: Any) -> bool:
        return self._button("form_submit_button", args, kwargs)

    # ------------------------------------------------------- misc functions

    def cache_resource(self, *args: Any, **kwargs: Any) -> Any:
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]
        return lambda fn: fn

    cache_data = cache_resource

    def get_option(self, name: str) -> Any:
        return self.options.get(name)

    def Page(self, path: Any, **kwargs: Any) -> types.SimpleNamespace:  # noqa: N802 - mirrors st.Page
        return types.SimpleNamespace(path=str(path), title=kwargs.get("title", ""), run=lambda: None)

    def navigation(self, pages: list, **kwargs: Any) -> Any:
        return pages[0]

    # ----------------------------------------------------- test-facing API

    @property
    def text(self) -> str:
        """Everything shown in the last run. HTML entities are decoded (the app escapes apostrophes etc.)."""
        return html.unescape("\n".join(self.output))

    def buttons(self) -> list[str]:
        """Labels/keys of every button drawn in the last run."""
        return list(self._registry)

    def drew(self, key_or_label: str) -> bool:
        return key_or_label in self._registry


# Logical page names used by the tests -> file in views/ (Step 3 of the workflow replaced "new_application")
_PAGE_FILES = {"new_application": "connect_details", "send": "generate_send", "connect": "connect_details"}


class FakeApp:
    """Context manager: installs the fake `streamlit`, runs pages from views/, tracks session state."""

    def __init__(self) -> None:
        self.st = FakeStreamlit()
        self._saved: dict[str, Any] = {}

    def __enter__(self) -> "FakeApp":
        # Only `streamlit` and `ui.*` are swapped. (Restoring ALL of sys.modules would also evict numpy/pandas,
        # which views/dashboard.py imports, and C-extension modules cannot be imported twice in one process.)
        self._saved = {n: m for n, m in sys.modules.items() if n == "streamlit" or n == "ui" or n.startswith("ui.")}
        for name in self._saved:
            del sys.modules[name]
        sys.modules["streamlit"] = self.st
        return self

    def __exit__(self, *exc: object) -> None:
        for name in [n for n in sys.modules if n == "streamlit" or n == "ui" or n.startswith("ui.")]:
            del sys.modules[name]
        sys.modules.update(self._saved)

    # session
    def set(self, key: str, value: Any) -> None:
        """Simulate the user filling in the widget with this key."""
        self.st.session_state[key] = value

    def upload(self, key: str, name: str, data: bytes) -> None:
        self.st.session_state[key] = FakeUpload(name, data)

    @property
    def state(self) -> _SessionState:
        return self.st.session_state

    # running
    def run_callable(self, fn, clicks: tuple[str, ...] | list[str] = ()) -> FakeStreamlit:
        """Run a UI function (e.g. ui.auth_pages.render) the way a page script runs: reruns are replayed."""
        st = self.st
        st.switched_to = None
        pressed = set(clicks)
        for _attempt in range(10):
            st.output = []
            st.pressed = pressed
            st._new_registry = {}
            rerun = False
            try:
                with contextlib.suppress(StopScript):
                    fn()
            except RerunScript:
                rerun = True
            finally:
                st._registry = st._new_registry
            if not rerun:
                break
            pressed = set()
        else:
            raise AssertionError("too many reruns")
        return st

    def run(self, page: str, clicks: tuple[str, ...] | list[str] = ()) -> FakeStreamlit:
        """Run views/<page>.py once (plus any reruns it asks for). `clicks` are button keys pressed."""
        st = self.st
        page = _PAGE_FILES.get(page, page)
        path = ROOT / "views" / f"{page}.py"
        st.switched_to = None
        pressed = set(clicks)
        for key in clicks:  # callbacks run before the script, using the buttons of the previous render
            callback, args, kwargs = st._registry.get(key, (None, (), {}))
            if callback:
                callback(*args, **kwargs)
        for _attempt in range(10):
            st.output = []
            st.pressed = pressed
            st._new_registry = {}
            rerun = False
            try:
                with contextlib.suppress(StopScript):
                    runpy.run_path(str(path), run_name="__main__")
            except RerunScript:
                rerun = True
            finally:
                st._registry = st._new_registry
            if not rerun:
                break
            pressed = set()
        else:
            raise AssertionError(f"{page}: too many reruns (infinite rerun loop?)")
        return st
