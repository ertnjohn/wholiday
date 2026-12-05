# Testler için Streamlit taklidi.
#
# Arayüz kodunu (app/app.py) gerçek Streamlit olmadan baştan sona çalıştırıp hata
# vermediğini ve doğru mesajları gösterdiğini kontrol etmeye yarar. Ekrana bir şey
# çizmez; çağrılan her gösterim fonksiyonunu `calls` listesine kaydeder.
from __future__ import annotations

import types
from contextlib import contextmanager


class SessionState(dict):
    def __getattr__(self, k):
        try:
            return self[k]
        except KeyError as ex:
            raise AttributeError(k) from ex

    def __setattr__(self, k, v):
        self[k] = v


class _Ctx:
    # with st.columns(...)[0]: / with st.form(...): gibi kullanımlar için
    def __init__(self, st):
        self._st = st

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __getattr__(self, name):
        return getattr(self._st, name)


def make_fake_streamlit(submit: bool = False):
    st = types.ModuleType("streamlit")
    st.calls = []
    st.session_state = SessionState()
    st.secrets = {}
    st._submit = submit

    def record(kind):
        def f(*args, **kwargs):
            st.calls.append((kind, args[0] if args else None))
        return f

    for kind in ("set_page_config", "title", "caption", "info", "warning", "error", "success",
                 "subheader", "markdown", "write", "metric", "map", "divider", "table",
                 "link_button", "dataframe", "pydeck_chart"):
        setattr(st, kind, record(kind))

    def cache_resource(fn):
        memo = {}

        def wrapper(*args):
            if args not in memo:
                memo[args] = fn(*args)
            return memo[args]
        return wrapper
    st.cache_resource = cache_resource
    st.cache_data = cache_resource

    def widget(default_from):
        def f(label, *args, key=None, **kwargs):
            if key is not None and key in st.session_state:
                return st.session_state[key]
            value = default_from(args, kwargs)
            if key is not None:
                st.session_state[key] = value
            return value
        return f

    st.slider = widget(lambda a, k: k.get("value", a[0] if a else 1))
    st.number_input = widget(lambda a, k: k.get("value", k.get("min_value", 0)))
    st.selectbox = widget(lambda a, k: (k.get("options") or a[0])[0])
    st.radio = widget(lambda a, k: (k.get("options") or a[0])[0])
    st.date_input = widget(lambda a, k: k.get("value"))
    st.time_input = widget(lambda a, k: k.get("value"))
    st.checkbox = widget(lambda a, k: k.get("value", False))

    def button(label, key=None, on_click=None, args=(), **kwargs):
        st.calls.append(("button", label))
        return False
    st.button = button

    def form_submit_button(label, **kwargs):
        pressed, st._submit = st._submit, False
        return pressed
    st.form_submit_button = form_submit_button

    st.columns = lambda spec, **k: [_Ctx(st) for _ in range(spec if isinstance(spec, int) else len(spec))]
    st.tabs = lambda labels: [_Ctx(st) for _ in labels]
    st.container = lambda **k: _Ctx(st)
    st.form = lambda *a, **k: _Ctx(st)
    st.expander = lambda *a, **k: _Ctx(st)

    @contextmanager
    def spinner(text=""):
        yield
    st.spinner = spinner
    return st


def make_fake_pydeck():
    # pydeck taklidi: yalnızca app.py'nin kullandığı sınıflar; verilen argümanları saklar
    pdk = types.ModuleType("pydeck")

    class _Obj:
        def __init__(self, *args, **kwargs):
            self.args, self.kwargs = args, kwargs

    pdk.Layer = type("Layer", (_Obj,), {})
    pdk.Deck = type("Deck", (_Obj,), {})
    pdk.ViewState = type("ViewState", (_Obj,), {})
    return pdk
