"""The dashboard's entry point: navigation only. Start it with `./weekly ui`.

Add a page by writing `ui/pages/<name>.py` and listing it here.
"""
from __future__ import annotations

import os
import sys

import streamlit as st

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [p for p in (os.path.dirname(HERE),) if p not in sys.path]

from ui import data  # noqa: E402

st.set_page_config(page_title="FPL workspace", page_icon="⚽", layout="wide")

page = st.navigation([
    st.Page(os.path.join(HERE, "pages", "status.py"), title="Status",
            icon=":material/monitor_heart:", default=True),
])

with st.sidebar:
    if st.button("Reload data", icon=":material/refresh:", width="stretch",
                 help="Read the databases and the FPL API again. This does not "
                      "rebuild anything."):
        data.refresh()

try:
    page.run()
except data.Unavailable as e:
    st.warning(str(e), icon=":material/database_off:")
