"""
KoboToolbox Server Health Checker
A Streamlit dashboard for superusers of private Kobo deployments.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from streamlit_option_menu import option_menu

from api_client import KoboClient, KoboAPIError, days_since, geolocate_ips, parse_dt

# ─────────────────────────── page config ────────────────────────────
st.set_page_config(
    page_title="Kobo Health Checker",
    page_icon="🩺",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ─────────────────────────── custom CSS ─────────────────────────────
st.markdown(
    """
    <style>
    /* Main background */
    .stApp { background-color: #0f1117; }

    /* Metric cards */
    .metric-card {
        background: #1e2130;
        border-radius: 10px;
        padding: 18px 22px;
        border-left: 4px solid;
        margin-bottom: 8px;
    }
    .metric-card.ok    { border-color: #21c55d; }
    .metric-card.warn  { border-color: #f59e0b; }
    .metric-card.crit  { border-color: #ef4444; }
    .metric-card.info  { border-color: #3b82f6; }

    .metric-label { font-size: 0.78rem; color: #9ca3af; font-weight: 600;
                    text-transform: uppercase; letter-spacing: 0.05em; }
    .metric-value { font-size: 2.1rem; font-weight: 700; color: #f1f5f9; line-height: 1; }
    .metric-sub   { font-size: 0.8rem; color: #6b7280; margin-top: 4px; }

    /* Anomaly row */
    .anomaly-row {
        background: #1e2130;
        border-radius: 8px;
        padding: 12px 16px;
        margin-bottom: 6px;
        border-left: 4px solid;
        display: flex;
        align-items: center;
        gap: 12px;
    }
    .anomaly-row.crit  { border-color: #ef4444; }
    .anomaly-row.warn  { border-color: #f59e0b; }
    .anomaly-row.info  { border-color: #3b82f6; }

    /* Sidebar tweaks */
    section[data-testid="stSidebar"] { background: #0d0f1a !important; }
    section[data-testid="stSidebar"] * { color: #e2e8f0 !important; }

    /* Health score ring text */
    .score-label {
        text-align: center;
        font-size: 3.5rem;
        font-weight: 800;
        line-height: 1;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ─────────────────────────── helpers ────────────────────────────────

def card(label: str, value, sub: str = "", level: str = "info") -> None:
    st.markdown(
        f"""
        <div class="metric-card {level}">
            <div class="metric-label">{label}</div>
            <div class="metric-value">{value}</div>
            {"<div class='metric-sub'>" + sub + "</div>" if sub else ""}
        </div>
        """,
        unsafe_allow_html=True,
    )


def anomaly(text: str, level: str = "warn", detail: str = "") -> None:
    icon = {"crit": "🔴", "warn": "🟡", "info": "🔵"}.get(level, "⚪")
    st.markdown(
        f"""
        <div class="anomaly-row {level}">
            <span style="font-size:1.2rem">{icon}</span>
            <div>
                <div style="color:#f1f5f9;font-weight:600">{text}</div>
                {"<div style='color:#9ca3af;font-size:0.8rem'>" + detail + "</div>" if detail else ""}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def health_gauge(score: int) -> go.Figure:
    color = "#21c55d" if score >= 75 else "#f59e0b" if score >= 50 else "#ef4444"
    fig = go.Figure(
        go.Indicator(
            mode="gauge+number",
            value=score,
            number={"font": {"size": 52, "color": color}, "suffix": "%"},
            gauge={
                "axis": {"range": [0, 100], "tickcolor": "#4b5563", "tickfont": {"color": "#9ca3af"}},
                "bar": {"color": color, "thickness": 0.25},
                "bgcolor": "#1e2130",
                "bordercolor": "#374151",
                "borderwidth": 1,
                "steps": [
                    {"range": [0, 50], "color": "#1f1117"},
                    {"range": [50, 75], "color": "#1f1a0f"},
                    {"range": [75, 100], "color": "#0f1a13"},
                ],
                "threshold": {
                    "line": {"color": color, "width": 3},
                    "thickness": 0.75,
                    "value": score,
                },
            },
        )
    )
    fig.update_layout(
        paper_bgcolor="#0f1117",
        font_color="#f1f5f9",
        height=280,
        margin=dict(t=20, b=10, l=20, r=20),
    )
    return fig


@st.cache_data(ttl=300, show_spinner=False)
def fetch_users(_client: KoboClient) -> list[dict]:
    return _client.get_users()


@st.cache_data(ttl=300, show_spinner=False)
def fetch_assets(_client: KoboClient) -> list[dict]:
    return _client.get_assets()


@st.cache_data(ttl=300, show_spinner=False)
def fetch_access_logs(_client: KoboClient, q: str) -> list[dict]:
    return _client.get_access_logs(q=q if q else None)


@st.cache_data(ttl=300, show_spinner=False)
def fetch_audit_logs(_client: KoboClient, q: str) -> list[dict]:
    return _client.get_audit_logs(q=q if q else None)


@st.cache_data(ttl=300, show_spinner=False)
def fetch_project_history(_client: KoboClient, q: str) -> list[dict]:
    return _client.get_project_history_logs(q=q if q else None)


# ─────────────────────────── sidebar ────────────────────────────────

_phase = st.session_state.get("app_phase", "input")

with st.sidebar:
    st.markdown("## 🩺 Kobo Health Checker")
    st.markdown("---")

    # ── Phase 1: credentials ─────────────────────────────────────────
    if _phase == "input":
        st.markdown("### 1️⃣ Connect")
        _server_url = st.text_input(
            "Server URL",
            value=st.session_state.get("server_url", ""),
            placeholder="https://kobo.example.org",
        )
        _auth_method = st.radio("Authentication", ["Token", "Basic Auth"], horizontal=True)
        if _auth_method == "Token":
            _token = st.text_input("API Token", type="password")
            _credential = _token
        else:
            _uname = st.text_input("Username")
            _pwd = st.text_input("Password", type="password")
            _credential = (_uname, _pwd)

        st.markdown("---")
        if st.button("🔐 Authenticate", type="primary", use_container_width=True):
            if not _server_url or not _credential or (
                _auth_method == "Basic Auth" and not _credential[0]
            ):
                st.error("Please fill in server URL and credentials.")
            else:
                with st.spinner("Authenticating…"):
                    try:
                        _client = KoboClient(
                            _server_url,
                            "token" if _auth_method == "Token" else "basic",
                            _credential,
                        )
                        _me = _client.verify_connection()
                        _is_su = _client.check_superuser(_me.get("username", ""))
                        _pvs = _client.get_project_views() if _is_su else []
                        st.session_state["client"] = _client
                        st.session_state["me"] = _me
                        st.session_state["server_url"] = _server_url
                        st.session_state["is_superuser"] = _is_su
                        st.session_state["project_views"] = _pvs
                        st.session_state["app_phase"] = "configure"
                        st.cache_data.clear()
                        st.rerun()
                    except KoboAPIError as _e:
                        st.error(str(_e))
                    except Exception as _e:
                        st.error(f"Unexpected error: {_e}")

    # ── Phase 2: configure ────────────────────────────────────────────
    elif _phase == "configure":
        _me = st.session_state["me"]
        _is_su = st.session_state["is_superuser"]
        st.success(f"🔐 **{_me.get('username')}**")
        st.caption(st.session_state["server_url"])
        if not _is_su:
            st.warning("Not a superuser — logs and users unavailable.")

        st.markdown("---")
        st.markdown("### 2️⃣ Thresholds")
        _inact = st.slider("User inactivity alert (days)", 30, 365,
                           st.session_state.get("cfg_inactivity", 90), step=10)
        _stale = st.slider("Project stale alert (days)", 30, 365,
                           st.session_state.get("cfg_stale", 120), step=10)
        _tfd = st.selectbox("Log window", [2, 7, 14, 30, 60, 90, 180],
                            index=[2, 7, 14, 30, 60, 90, 180].index(
                                st.session_state.get("cfg_timeframe", 2)),
                            format_func=lambda x: f"Last {x} days")
        _min_ip = st.slider("Flag user with IPs from ≥ N countries", 2, 10,
                            st.session_state.get("cfg_min_ip", 2))

        st.markdown("---")
        st.markdown("### 3️⃣ Project View")
        _pvs = st.session_state.get("project_views", [])
        _pv_uid = None
        _pv_name = None
        if _pvs:
            _pv_opts = {v.get("name", v.get("uid", "?")): v.get("uid") for v in _pvs}
            _default_pv = st.session_state.get("selected_project_view_name",
                                                list(_pv_opts.keys())[0])
            _chosen_pv_name = st.selectbox(
                "Select project view",
                list(_pv_opts.keys()),
                index=list(_pv_opts.keys()).index(_default_pv)
                      if _default_pv in _pv_opts else 0,
                help="Choose the view that covers all projects you want to analyse.",
            )
            _pv_uid = _pv_opts[_chosen_pv_name]
            _pv_name = _chosen_pv_name
        elif _is_su:
            st.info("No project views found on this server.")

        st.markdown("---")
        _col1, _col2 = st.columns(2)
        with _col1:
            if st.button("← Back", use_container_width=True):
                for _k in ("client", "me", "server_url", "is_superuser",
                           "project_views", "app_phase"):
                    st.session_state.pop(_k, None)
                st.rerun()
        with _col2:
            if st.button("🚀 Connect & Analyze", type="primary", use_container_width=True):
                st.session_state["cfg_inactivity"] = _inact
                st.session_state["cfg_stale"] = _stale
                st.session_state["cfg_timeframe"] = _tfd
                st.session_state["cfg_min_ip"] = _min_ip
                st.session_state["selected_project_view_uid"] = _pv_uid
                st.session_state["selected_project_view_name"] = _pv_name
                st.session_state["app_phase"] = "loading"
                st.rerun()

    # ── Phase "loading" / "ready": status panel ───────────────────────
    else:
        st.success(f"✅ **{st.session_state['me'].get('username')}**")
        st.caption(st.session_state["server_url"])

        st.markdown("---")
        st.markdown("### ⚙️ Thresholds")
        _inact = st.slider("User inactivity alert (days)", 30, 365,
                           st.session_state.get("cfg_inactivity", 90), step=10,
                           key="ready_inactivity")
        _stale = st.slider("Project stale alert (days)", 30, 365,
                           st.session_state.get("cfg_stale", 120), step=10,
                           key="ready_stale")
        _tfd = st.selectbox("Log window", [2, 7, 14, 30, 60, 90, 180],
                            index=[2, 7, 14, 30, 60, 90, 180].index(
                                st.session_state.get("cfg_timeframe", 2)),
                            format_func=lambda x: f"Last {x} days",
                            key="ready_timeframe")
        _min_ip = st.slider("Flag user with IPs from ≥ N countries", 2, 10,
                            st.session_state.get("cfg_min_ip", 2),
                            key="ready_min_ip")
        # Push any edits back so they survive reruns
        st.session_state["cfg_inactivity"] = _inact
        st.session_state["cfg_stale"] = _stale
        st.session_state["cfg_timeframe"] = _tfd
        st.session_state["cfg_min_ip"] = _min_ip

        st.markdown("---")
        _pv_name = st.session_state.get("selected_project_view_name", "—")
        if "kobo_assets" in st.session_state:
            st.caption(f"📁 **{len(st.session_state['kobo_assets']):,}** projects · {_pv_name}")
        if "kobo_access_logs" in st.session_state:
            _n_logs = len(st.session_state["kobo_access_logs"])
            _capped = _n_logs >= KoboClient.MAX_ACCESS_LOGS
            st.caption(f"📋 **{_n_logs:,}** log entries{'  ⚠️ capped' if _capped else ''}")

        st.markdown("---")
        if st.button("🔄 Reload all data", use_container_width=True):
            for _k in ("kobo_assets", "kobo_access_logs", "kobo_users_raw"):
                st.session_state.pop(_k, None)
            st.session_state["app_phase"] = "loading"
            st.rerun()
        if st.button("🔓 Disconnect", use_container_width=True):
            for _k in list(st.session_state.keys()):
                del st.session_state[_k]
            st.rerun()


# ─────────────────────────── phase gates ─────────────────────────────

if _phase == "input":
    st.markdown(
        """
        <div style="text-align:center;padding:80px 40px">
            <div style="font-size:4rem">🩺</div>
            <h1 style="color:#f1f5f9;margin:16px 0 8px">Kobo Server Health Checker</h1>
            <p style="color:#9ca3af;font-size:1.1rem;max-width:520px;margin:auto">
                Enter your Kobo private server URL and superuser credentials in the sidebar,
                then click <strong>🔐 Authenticate</strong> to get started.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.stop()

if _phase == "configure":
    st.markdown(
        """
        <div style="text-align:center;padding:60px 40px">
            <div style="font-size:3rem">⚙️</div>
            <h2 style="color:#f1f5f9;margin:16px 0 8px">Configure & Connect</h2>
            <p style="color:#9ca3af;font-size:1rem;max-width:480px;margin:auto">
                Set your thresholds, choose the project view that covers all projects,
                then click <strong>🚀 Connect & Analyze</strong> in the sidebar.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.stop()

# ══════════════════════════════════════════════════════════════════
# LOADING SCREEN  (phase == "loading")
# ══════════════════════════════════════════════════════════════════

if _phase == "loading":
    import time as _load_time

    client = st.session_state["client"]
    is_superuser = st.session_state["is_superuser"]
    view_uid = st.session_state.get("selected_project_view_uid")
    view_name = st.session_state.get("selected_project_view_name", "selected view")
    _timeframe = st.session_state.get("cfg_timeframe", 2)
    cutoff_str = (datetime.now(timezone.utc) - timedelta(days=_timeframe)).strftime("%Y-%m-%d")

    st.markdown("## ⏳ Loading data…")
    st.caption(f"Server: `{st.session_state['server_url']}`")
    st.markdown("---")

    # Step 1 — Users
    with st.spinner("Loading users…"):
        try:
            _users = client.get_users() if is_superuser else []
            st.session_state["kobo_users_raw"] = _users
        except KoboAPIError as _e:
            st.error(f"Failed to load users: {_e}")
            st.stop()
    st.success(f"✅ **{len(_users):,}** users loaded")

    # Step 2 — Projects (with progress bar)
    if view_uid:
        st.markdown(f"**Loading projects from** `{view_name}`…")
        _proj_bar = st.progress(0.0, text="Starting…")
        _all_assets: list = []
        try:
            for _batch, _fetched, _total in client.stream_project_view_assets(view_uid):
                _all_assets.extend(_batch)
                _pct = min(_fetched / _total, 1.0) if _total > 0 else 0.0
                _proj_bar.progress(_pct, text=f"{_fetched:,} / {_total:,} projects")
            _proj_bar.progress(1.0, text=f"Done — {len(_all_assets):,} projects")
            st.session_state["kobo_assets"] = _all_assets
            st.success(f"✅ **{len(_all_assets):,}** projects loaded")
        except Exception as _e:
            st.error(f"Failed to load projects: {_e}")
            st.stop()
    else:
        st.session_state["kobo_assets"] = []
        st.warning("No project view selected — skipping projects.")

    # Step 3 — Access logs (counter, capped at 100k)
    if is_superuser:
        st.markdown(f"**Loading access logs** since `{cutoff_str}`…")
        _log_counter = st.empty()
        _all_logs: list = []
        _t0_log = _load_time.monotonic()
        _page = 0
        try:
            for _batch, _fetched, _ in client.stream_access_logs(cutoff_str):
                _all_logs.extend(_batch)
                _page += 1
                _elapsed = _load_time.monotonic() - _t0_log
                _rate = _fetched / _elapsed if _elapsed > 0 else 0
                _log_counter.info(
                    f"📋 {_fetched:,} records · page {_page} · "
                    f"{_elapsed:.0f}s · {_rate:.0f} rec/s"
                )
            _capped = len(_all_logs) >= client.MAX_ACCESS_LOGS
            st.session_state["kobo_access_logs"] = _all_logs
            _cap_note = f"  *(capped at {client.MAX_ACCESS_LOGS:,})*" if _capped else ""
            st.success(f"✅ **{len(_all_logs):,}** access log entries loaded{_cap_note}")
        except Exception as _e:
            st.error(f"Failed to load access logs: {_e}")
            st.stop()
    else:
        st.session_state["kobo_access_logs"] = []

    st.session_state["app_phase"] = "ready"
    st.rerun()


# ══════════════════════════════════════════════════════════════════
# READY — resolve all session state into local variables
# ══════════════════════════════════════════════════════════════════

client: KoboClient = st.session_state["client"]
me = st.session_state["me"]
is_superuser = st.session_state["is_superuser"]
user_inactivity_days: int = st.session_state.get("cfg_inactivity", 90)
project_stale_days: int = st.session_state.get("cfg_stale", 120)
timeframe_days: int = st.session_state.get("cfg_timeframe", 2)
min_ip_countries: int = st.session_state.get("cfg_min_ip", 2)
cutoff_str = (datetime.now(timezone.utc) - timedelta(days=timeframe_days)).strftime("%Y-%m-%d")

users_raw: list[dict] = st.session_state.get("kobo_users_raw", [])
assets_raw: list[dict] = st.session_state.get("kobo_assets", [])
access_raw: list[dict] = st.session_state.get("kobo_access_logs", [])

if not is_superuser:
    st.warning(
        "⚠️ Connected as a **non-superuser** — logs and user lists are unavailable. "
        "Only project checks will run."
    )

# ─────────────────────────── navigation ─────────────────────────────

selected_tab = option_menu(
    menu_title=None,
    options=["Overview", "Users", "Projects", "Security", "Audit Logs"],
    icons=["speedometer2", "people-fill", "folder2-open", "shield-lock-fill", "journal-text"],
    menu_icon="cast",
    default_index=0,
    orientation="horizontal",
    styles={
        "container": {"padding": "0", "background-color": "#0d0f1a"},
        "icon": {"color": "#9ca3af", "font-size": "15px"},
        "nav-link": {"font-size": "14px", "color": "#9ca3af",
                     "--hover-color": "#1e2130"},
        "nav-link-selected": {"background-color": "#1e2130", "color": "#f1f5f9",
                               "font-weight": "600"},
    },
)


def render_access_log_loader(client: KoboClient, since_date: str, timeframe_days: int) -> bool:
    """
    Renders a load button with a live counter.
    Returns True if data is already loaded (caller can proceed),
    False if loading hasn't happened yet or failed (caller should st.stop()).
    """
    if "kobo_access_logs" in st.session_state:
        return True

    import time as _time

    st.info(
        f"Access logs for the last **{timeframe_days} days** have not been loaded yet.  \n"
        f"Queries `log_type:access` entries from `/api/v2/audit-logs/` "
        f"since **{since_date}**."
    )

    if not st.button("Load Access Logs", type="primary"):
        return False

    all_logs: list[dict] = []
    t0 = _time.monotonic()
    page = 0

    with st.status("Fetching access logs…", expanded=True) as status:
        counter = st.empty()
        try:
            for batch, fetched, _ in client.stream_access_logs(since_date):
                all_logs.extend(batch)
                page += 1
                elapsed = _time.monotonic() - t0
                rate = fetched / elapsed if elapsed > 0 else 0
                counter.markdown(
                    f"| | |\n|---|---|\n"
                    f"| **Records fetched** | {fetched:,} |\n"
                    f"| **Pages completed** | {page} |\n"
                    f"| **Elapsed** | {elapsed:.0f}s |\n"
                    f"| **Rate** | {rate:.0f} rec/s |"
                )
        except Exception as e:
            status.update(label="Load failed", state="error")
            st.error(str(e))
            return False

    elapsed = _time.monotonic() - t0
    capped = len(all_logs) >= client.MAX_ACCESS_LOGS
    st.session_state["kobo_access_logs"] = all_logs
    msg = f"Loaded **{len(all_logs):,}** records in {elapsed:.1f}s"
    if capped:
        msg += f" *(capped at {client.MAX_ACCESS_LOGS:,} — reduce the time window for full coverage)*"
    st.success(msg + " — reloading…")
    st.rerun()
    return False  # rerun takes over before this is reached




# ══════════════════════════════════════════════════════════════════
# DATA PROCESSING
# ══════════════════════════════════════════════════════════════════

now_utc = datetime.now(timezone.utc)


# ── Users ──────────────────────────────────────────────────────────
def process_users(users: list[dict]) -> pd.DataFrame:
    rows = []
    for u in users:
        last_login = parse_dt(u.get("last_login"))
        date_joined = parse_dt(u.get("date_joined"))
        meta = u.get("metadata") or {}
        rows.append({
            "username": u.get("username", ""),
            "email": u.get("email", ""),
            "is_active": u.get("is_active", False),
            "is_superuser": u.get("is_superuser", False),
            "date_joined": date_joined,
            "last_login": last_login,
            "days_since_login": days_since(last_login),
            "days_since_joined": days_since(date_joined),
            "asset_count": u.get("asset_count", 0),
            "name": meta.get("name", ""),
            "country": meta.get("country", ""),
            "organization": meta.get("organization", ""),
            "sector": meta.get("sector", ""),
        })
    return pd.DataFrame(rows)


# ── Assets / Projects ──────────────────────────────────────────────
def process_assets(assets: list[dict]) -> pd.DataFrame:
    rows = []
    for a in assets:
        last_sub = parse_dt(a.get("deployment__last_submission_time"))
        date_deployed = parse_dt(a.get("date_deployed"))
        date_modified = parse_dt(a.get("date_modified"))
        settings = a.get("settings") or {}
        rows.append({
            "uid": a.get("uid", ""),
            "name": a.get("name", "Untitled"),
            "asset_type": a.get("asset_type", ""),
            "deployment_status": a.get("deployment_status", ""),
            "submission_count": a.get("deployment__submission_count") or 0,
            "last_submission_time": last_sub,
            "days_since_submission": days_since(last_sub),
            "date_deployed": date_deployed,
            "date_modified": date_modified,
            "days_since_modified": days_since(date_modified),
            "owner": a.get("owner__username", ""),
            "country": settings.get("country", [{}])[0].get("value", "") if settings.get("country") else "",
            "sector": settings.get("sector", {}).get("value", "") if isinstance(settings.get("sector"), dict) else settings.get("sector", ""),
            "has_deployment": a.get("has_deployment", False),
        })
    df = pd.DataFrame(rows)
    return df


# ── Access Logs ────────────────────────────────────────────────────
def process_access_logs(logs: list[dict]) -> pd.DataFrame:
    rows = []
    for log in logs:
        meta = log.get("metadata") or {}
        dt = parse_dt(log.get("date_created"))
        rows.append({
            "date_created": dt,
            "user_uid": log.get("user_uid", ""),
            "username": log.get("username", ""),
            "ip_address": meta.get("ip_address", ""),
            "auth_type": meta.get("auth_type", ""),
            "source": meta.get("source", ""),
            "hour": dt.hour if dt else None,
            "date": dt.date() if dt else None,
        })
    return pd.DataFrame(rows)


# ── Audit Logs ─────────────────────────────────────────────────────
def process_audit_logs(logs: list[dict]) -> pd.DataFrame:
    rows = []
    for log in logs:
        meta = log.get("metadata") or {}
        dt = parse_dt(log.get("date_created"))
        rows.append({
            "date_created": dt,
            "username": log.get("username", ""),
            "action": log.get("action", ""),
            "log_type": log.get("log_type", ""),
            "object_id": log.get("object_id", ""),
            "app_label": log.get("app_label", ""),
            "model_name": log.get("model_name", ""),
            "ip_address": meta.get("ip_address", ""),
            "asset_uid": meta.get("asset_uid", ""),
            "metadata": meta,
            "date": dt.date() if dt else None,
        })
    return pd.DataFrame(rows)


df_users = process_users(users_raw)
df_assets = process_assets(assets_raw)
# Both Security and Audit tabs share the same lazily-loaded dataset.
# process_access_logs and process_audit_logs both parse the same log records
# (log_type:access from /api/v2/audit-logs/); df_audit is just a second view.
df_access = process_access_logs(access_raw)
df_audit = process_audit_logs(access_raw)


# ══════════════════════════════════════════════════════════════════
# HEALTH SCORE COMPUTATION
# ══════════════════════════════════════════════════════════════════

issues: list[tuple[str, str, str]] = []  # (level, category, description)
score = 100


def penalise(pts: int, level: str, category: str, desc: str):
    global score
    score = max(0, score - pts)
    issues.append((level, category, desc))


# User checks
if not df_users.empty:
    ghost_users = df_users[
        df_users["is_active"] & (df_users["days_since_login"].notna()) &
        (df_users["days_since_login"] > user_inactivity_days)
    ]
    if len(ghost_users) > 0:
        penalise(min(15, len(ghost_users) * 2), "warn", "Users",
                 f"{len(ghost_users)} active user(s) inactive for >{user_inactivity_days} days")

    never_logged = df_users[df_users["is_active"] & df_users["last_login"].isna()]
    if len(never_logged) > 0:
        penalise(min(10, len(never_logged)), "warn", "Users",
                 f"{len(never_logged)} active user(s) have never logged in")

    inactive_with_assets = df_users[
        ~df_users["is_active"] & (df_users["asset_count"] > 0)
    ]
    if len(inactive_with_assets) > 0:
        penalise(min(10, len(inactive_with_assets) * 2), "warn", "Users",
                 f"{len(inactive_with_assets)} inactive user(s) still own projects")


# Project checks
if not df_assets.empty:
    surveys = df_assets[df_assets["asset_type"] == "survey"]
    deployed = surveys[surveys["deployment_status"] == "deployed"]
    stale = deployed[
        deployed["days_since_submission"].notna() &
        (deployed["days_since_submission"] > project_stale_days)
    ]
    if len(stale) > 0:
        penalise(min(15, len(stale) * 2), "warn", "Projects",
                 f"{len(stale)} deployed project(s) with no submissions for >{project_stale_days} days")

    zero_subs_deployed = deployed[deployed["submission_count"] == 0]
    if len(zero_subs_deployed) > 0:
        penalise(min(10, len(zero_subs_deployed)), "info", "Projects",
                 f"{len(zero_subs_deployed)} deployed project(s) with zero submissions ever")

    old_drafts = surveys[
        (surveys["deployment_status"] == "draft") &
        surveys["days_since_modified"].notna() &
        (surveys["days_since_modified"] > 365)
    ]
    if len(old_drafts) > 0:
        penalise(min(5, len(old_drafts)), "info", "Projects",
                 f"{len(old_drafts)} draft project(s) untouched for >1 year")


# Security / access log checks
if not df_access.empty:
    # Users accessing from many different countries
    if not df_access["ip_address"].isna().all():
        user_ips = df_access.groupby("username")["ip_address"].apply(set).to_dict()
        # count unique IPs per user as a proxy (geo enrichment happens in Security tab)
        heavy_ip_users = {u: ips for u, ips in user_ips.items() if len(ips) >= 10}
        if heavy_ip_users:
            penalise(min(20, len(heavy_ip_users) * 3), "crit", "Security",
                     f"{len(heavy_ip_users)} user(s) accessed from 10+ distinct IP addresses")

    # Off-hours access (between midnight and 5am UTC) — rough heuristic
    off_hours = df_access[df_access["hour"].notna() & (df_access["hour"] < 5)]
    if len(off_hours) > 50:
        penalise(5, "warn", "Security",
                 f"{len(off_hours)} access events recorded between 00:00–05:00 UTC")


# Audit log checks
if not df_audit.empty:
    deletions = df_audit[df_audit["action"] == "delete"]
    if len(deletions) > 100:
        penalise(min(20, len(deletions) // 50), "crit", "Audit",
                 f"{len(deletions)} deletion events in the last {timeframe_days} days")

    perm_changes = df_audit[df_audit["action"].str.contains("permission|auth|superuser",
                                                              case=False, na=False)]
    if len(perm_changes) > 20:
        penalise(5, "warn", "Audit",
                 f"{len(perm_changes)} permission/auth change events in the log window")


# ══════════════════════════════════════════════════════════════════
# TAB: OVERVIEW
# ══════════════════════════════════════════════════════════════════

if selected_tab == "Overview":
    st.markdown(f"## System Health — `{st.session_state.server_url}`")
    st.caption(f"Connected as **{me.get('username')}** · Data window: last {timeframe_days} days · "
               f"Cache refreshes every 5 min")

    col_gauge, col_summary = st.columns([1, 2], gap="large")

    with col_gauge:
        label = "Excellent" if score >= 90 else "Good" if score >= 75 else "Fair" if score >= 50 else "Poor"
        st.plotly_chart(health_gauge(score), use_container_width=True)
        st.markdown(f"<div style='text-align:center;color:#9ca3af;font-size:0.9rem'>"
                    f"Overall Health: <strong style='color:#f1f5f9'>{label}</strong></div>",
                    unsafe_allow_html=True)

    with col_summary:
        st.markdown("### Findings")
        if not issues:
            st.success("✅ No issues detected — everything looks healthy.")
        for level, category, desc in sorted(issues, key=lambda x: {"crit": 0, "warn": 1, "info": 2}[x[0]]):
            anomaly(desc, level, f"Category: {category}")

    st.markdown("---")
    st.markdown("### Quick Stats")

    surveys_df = df_assets[df_assets["asset_type"] == "survey"] if not df_assets.empty else pd.DataFrame()
    projects_loaded = not surveys_df.empty
    n_deployed = len(surveys_df[surveys_df["deployment_status"] == "deployed"]) if projects_loaded else "—"
    n_draft = len(surveys_df[surveys_df["deployment_status"] == "draft"]) if projects_loaded else "—"
    n_archived = len(surveys_df[surveys_df["deployment_status"] == "archived"]) if projects_loaded else "—"
    n_active_users = len(df_users[df_users["is_active"]]) if not df_users.empty else "N/A"
    n_total_users = len(df_users) if not df_users.empty else "N/A"
    total_subs = f"{int(surveys_df['submission_count'].sum()):,}" if projects_loaded else "—"

    c1, c2, c3, c4, c5, c6 = st.columns(6)
    with c1:
        card("Total Users", n_total_users, "registered accounts", "info")
    with c2:
        card("Active Users", n_active_users, "can log in", "ok")
    with c3:
        card("Deployed Projects", n_deployed, "load Projects tab" if not projects_loaded else "live forms", "ok" if projects_loaded else "info")
    with c4:
        card("Draft Projects", n_draft, "" if projects_loaded else "load Projects tab", "info")
    with c5:
        card("Archived Projects", n_archived, "", "info")
    with c6:
        card("Total Submissions", total_subs, "across all projects", "info")

    if not surveys_df.empty:
        st.markdown("---")
        st.markdown("### Projects by Status")
        status_counts = surveys_df["deployment_status"].value_counts().reset_index()
        status_counts.columns = ["Status", "Count"]
        color_map = {"deployed": "#21c55d", "draft": "#3b82f6", "archived": "#9ca3af"}
        fig = px.bar(
            status_counts, x="Status", y="Count",
            color="Status", color_discrete_map=color_map,
            template="plotly_dark",
        )
        fig.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117",
                          showlegend=False, height=280, margin=dict(t=10, b=10))
        col_chart1, col_chart2 = st.columns(2)
        with col_chart1:
            st.plotly_chart(fig, use_container_width=True)

        with col_chart2:
            if not df_access.empty and "date" in df_access.columns:
                daily = df_access.groupby("date").size().reset_index(name="Logins")
                fig2 = px.area(daily, x="date", y="Logins", template="plotly_dark",
                               title=f"Daily Logins (last {timeframe_days}d)",
                               color_discrete_sequence=["#3b82f6"])
                fig2.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117",
                                   height=280, margin=dict(t=40, b=10))
                st.plotly_chart(fig2, use_container_width=True)
            else:
                st.info("Access log data unavailable (superuser required)")


# ══════════════════════════════════════════════════════════════════
# TAB: USERS
# ══════════════════════════════════════════════════════════════════

elif selected_tab == "Users":
    st.markdown("## 👥 User Analysis")

    if df_users.empty:
        st.warning("User data requires a superuser account.")
        st.stop()

    active_users = df_users[df_users["is_active"]]
    inactive_users = df_users[~df_users["is_active"]]
    superusers = df_users[df_users["is_superuser"]]
    never_logged = active_users[active_users["last_login"].isna()]
    ghost = active_users[
        active_users["days_since_login"].notna() &
        (active_users["days_since_login"] > user_inactivity_days)
    ]
    inactive_with_projects = inactive_users[inactive_users["asset_count"] > 0]

    c1, c2, c3, c4, c5 = st.columns(5)
    with c1:
        card("Total Users", len(df_users), "", "info")
    with c2:
        card("Active", len(active_users), "can log in", "ok")
    with c3:
        card("Inactive", len(inactive_users), "account disabled", "warn" if len(inactive_users) > 0 else "ok")
    with c4:
        card("Superusers", len(superusers), "full admin access", "warn" if len(superusers) > 3 else "ok")
    with c5:
        card("Ghost Users", len(ghost), f">{user_inactivity_days}d no login", "crit" if len(ghost) > 0 else "ok")

    st.markdown("---")
    tab1, tab2, tab3, tab4 = st.tabs(["🔍 Ghost / Inactive", "🔑 Superusers", "📊 Distribution", "📋 Full List"])

    with tab1:
        st.markdown(f"#### Active Users with No Login for >{user_inactivity_days} Days")
        if ghost.empty:
            st.success("No ghost users found.")
        else:
            show = ghost[["username", "email", "days_since_login", "last_login", "asset_count", "country", "organization"]].copy()
            show["last_login"] = show["last_login"].apply(lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else "Never")
            show.columns = ["Username", "Email", "Days Since Login", "Last Login", "Projects", "Country", "Org"]
            st.dataframe(show, use_container_width=True, hide_index=True)

        st.markdown("#### Never Logged In (Active Accounts)")
        if never_logged.empty:
            st.success("All active users have logged in at least once.")
        else:
            show2 = never_logged[["username", "email", "days_since_joined", "asset_count", "country"]].copy()
            show2.columns = ["Username", "Email", "Days Since Joined", "Projects", "Country"]
            st.dataframe(show2, use_container_width=True, hide_index=True)

        st.markdown("#### Inactive Accounts Still Owning Projects")
        if inactive_with_projects.empty:
            st.success("No inactive users with active projects.")
        else:
            anomaly(f"{len(inactive_with_projects)} disabled account(s) still own projects — consider reassigning ownership.", "crit")
            show3 = inactive_with_projects[["username", "email", "asset_count", "last_login"]].copy()
            show3["last_login"] = show3["last_login"].apply(lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else "Never")
            show3.columns = ["Username", "Email", "Projects Owned", "Last Login"]
            st.dataframe(show3, use_container_width=True, hide_index=True)

    with tab2:
        st.markdown("#### Superuser Accounts")
        if superusers.empty:
            st.info("No superusers found.")
        else:
            if len(superusers) > 5:
                anomaly(f"{len(superusers)} superuser accounts — consider minimising privileged access.", "warn")
            show_su = superusers[["username", "email", "is_active", "last_login", "days_since_login", "country"]].copy()
            show_su["last_login"] = show_su["last_login"].apply(lambda x: x.strftime("%Y-%m-%d %H:%M") if pd.notna(x) else "Never")
            show_su["is_active"] = show_su["is_active"].map({True: "✅ Active", False: "🔴 Disabled"})
            show_su.columns = ["Username", "Email", "Status", "Last Login", "Days Ago", "Country"]
            st.dataframe(show_su, use_container_width=True, hide_index=True)

    with tab3:
        col_a, col_b = st.columns(2)
        with col_a:
            if df_users["country"].notna().any():
                country_counts = df_users["country"].replace("", "Unknown").value_counts().reset_index()
                country_counts.columns = ["Country", "Users"]
                fig = px.pie(country_counts.head(15), names="Country", values="Users",
                             title="Users by Country", template="plotly_dark",
                             color_discrete_sequence=px.colors.qualitative.Bold)
                fig.update_layout(paper_bgcolor="#0f1117", height=350)
                st.plotly_chart(fig, use_container_width=True)

        with col_b:
            # Login recency histogram
            valid_logins = df_users[df_users["days_since_login"].notna()]
            if not valid_logins.empty:
                fig2 = px.histogram(
                    valid_logins, x="days_since_login", nbins=30,
                    title="Days Since Last Login Distribution",
                    template="plotly_dark", color_discrete_sequence=["#3b82f6"],
                    labels={"days_since_login": "Days Since Last Login"},
                )
                fig2.add_vline(x=user_inactivity_days, line_dash="dash", line_color="#ef4444",
                               annotation_text=f"Threshold ({user_inactivity_days}d)")
                fig2.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117", height=350)
                st.plotly_chart(fig2, use_container_width=True)

        if df_users["organization"].notna().any():
            org_counts = df_users["organization"].replace("", "Unknown").value_counts().head(20).reset_index()
            org_counts.columns = ["Organization", "Users"]
            fig3 = px.bar(org_counts, x="Users", y="Organization", orientation="h",
                          title="Users by Organization", template="plotly_dark",
                          color_discrete_sequence=["#8b5cf6"])
            fig3.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117", height=400,
                               yaxis={"autorange": "reversed"})
            st.plotly_chart(fig3, use_container_width=True)

    with tab4:
        search = st.text_input("🔎 Search users", placeholder="username, email, country…")
        display = df_users.copy()
        if search:
            mask = display.apply(lambda row: row.astype(str).str.contains(search, case=False).any(), axis=1)
            display = display[mask]
        show_all = display[["username", "email", "is_active", "is_superuser",
                             "last_login", "days_since_login", "asset_count",
                             "country", "organization"]].copy()
        show_all["last_login"] = show_all["last_login"].apply(lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else "Never")
        show_all["is_active"] = show_all["is_active"].map({True: "✅", False: "🔴"})
        show_all["is_superuser"] = show_all["is_superuser"].map({True: "⭐", False: ""})
        show_all.columns = ["Username", "Email", "Active", "Super", "Last Login", "Days Ago", "Projects", "Country", "Org"]
        st.dataframe(show_all, use_container_width=True, hide_index=True)
        st.caption(f"{len(display)} user(s) shown")


# ══════════════════════════════════════════════════════════════════
# TAB: PROJECTS
# ══════════════════════════════════════════════════════════════════

elif selected_tab == "Projects":
    st.markdown("## 📂 Project Health")

    if "kobo_assets" not in st.session_state:
        view_name = st.session_state.get("selected_project_view_name", "a project view")
        st.info(
            f"Projects not loaded yet.  \n"
            f"Select a project view and click **📂 Load Projects** in the sidebar."
        )
        st.stop()

    df_assets = process_assets(st.session_state["kobo_assets"])

    if df_assets.empty:
        st.warning("No projects found in the selected project view.")
        st.stop()

    surveys = df_assets[df_assets["asset_type"] == "survey"].copy()
    deployed = surveys[surveys["deployment_status"] == "deployed"]
    draft = surveys[surveys["deployment_status"] == "draft"]
    archived = surveys[surveys["deployment_status"] == "archived"]

    stale = deployed[
        deployed["days_since_submission"].notna() &
        (deployed["days_since_submission"] > project_stale_days)
    ]
    zero_subs = deployed[deployed["submission_count"] == 0]
    active_projects = deployed[
        deployed["days_since_submission"].notna() &
        (deployed["days_since_submission"] <= project_stale_days)
    ]
    old_drafts = draft[draft["days_since_modified"].notna() & (draft["days_since_modified"] > 365)]

    c1, c2, c3, c4, c5 = st.columns(5)
    with c1:
        card("Deployed", len(deployed), "live forms", "ok")
    with c2:
        card("Stale Deployed", len(stale), f">{project_stale_days}d no submissions", "warn" if len(stale) > 0 else "ok")
    with c3:
        card("Never Submitted", len(zero_subs), "deployed but empty", "warn" if len(zero_subs) > 0 else "ok")
    with c4:
        card("Drafts", len(draft), "", "info")
    with c5:
        card("Archived", len(archived), "", "info")

    st.markdown("---")
    tab1, tab2, tab3, tab4 = st.tabs(["⚠️ Stale / At Risk", "📈 Submission Analysis", "🗺️ Geographic", "📋 All Projects"])

    with tab1:
        st.markdown(f"#### Deployed Projects — No Submissions in >{project_stale_days} Days")
        if stale.empty:
            st.success("All deployed projects have received recent submissions.")
        else:
            show = stale[["name", "owner", "submission_count", "days_since_submission",
                          "last_submission_time", "date_deployed", "country", "sector"]].copy()
            show["last_submission_time"] = show["last_submission_time"].apply(
                lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else "Never")
            show["date_deployed"] = show["date_deployed"].apply(
                lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else "")
            show.columns = ["Project", "Owner", "Total Subs", "Days Stale", "Last Submission",
                            "Deployed On", "Country", "Sector"]
            st.dataframe(show.sort_values("Days Stale", ascending=False),
                         use_container_width=True, hide_index=True)

        st.markdown("#### Deployed Projects with Zero Submissions")
        if zero_subs.empty:
            st.success("All deployed projects have at least one submission.")
        else:
            show2 = zero_subs[["name", "owner", "date_deployed", "country", "sector"]].copy()
            show2["date_deployed"] = show2["date_deployed"].apply(
                lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else "Unknown")
            show2.columns = ["Project", "Owner", "Deployed On", "Country", "Sector"]
            st.dataframe(show2, use_container_width=True, hide_index=True)

        st.markdown("#### Drafts Untouched for >1 Year")
        if old_drafts.empty:
            st.success("No abandoned drafts found.")
        else:
            show3 = old_drafts[["name", "owner", "days_since_modified", "date_modified"]].copy()
            show3["date_modified"] = show3["date_modified"].apply(
                lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else "")
            show3.columns = ["Project", "Owner", "Days Untouched", "Last Modified"]
            st.dataframe(show3.sort_values("Days Untouched", ascending=False),
                         use_container_width=True, hide_index=True)

    with tab2:
        if not deployed.empty:
            col_a, col_b = st.columns(2)
            with col_a:
                top10 = deployed.nlargest(10, "submission_count")[["name", "submission_count"]]
                fig = px.bar(top10, x="submission_count", y="name", orientation="h",
                             title="Top 10 Projects by Submissions", template="plotly_dark",
                             color_discrete_sequence=["#21c55d"],
                             labels={"submission_count": "Submissions", "name": ""})
                fig.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117",
                                  height=350, yaxis={"autorange": "reversed"})
                st.plotly_chart(fig, use_container_width=True)
            with col_b:
                bins = pd.cut(deployed["submission_count"],
                              bins=[0, 1, 10, 100, 1000, 10000, float("inf")],
                              labels=["0", "1–10", "11–100", "101–1k", "1k–10k", ">10k"])
                bin_counts = bins.value_counts().sort_index().reset_index()
                bin_counts.columns = ["Range", "Projects"]
                fig2 = px.bar(bin_counts, x="Range", y="Projects",
                              title="Projects by Submission Volume", template="plotly_dark",
                              color_discrete_sequence=["#8b5cf6"])
                fig2.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117", height=350)
                st.plotly_chart(fig2, use_container_width=True)

            # Submission timeline (days since last submission)
            time_dist = deployed[deployed["days_since_submission"].notna()].copy()
            if not time_dist.empty:
                fig3 = px.histogram(time_dist, x="days_since_submission", nbins=40,
                                    title="Days Since Last Submission (Deployed Projects)",
                                    template="plotly_dark", color_discrete_sequence=["#f59e0b"],
                                    labels={"days_since_submission": "Days Since Last Submission"})
                fig3.add_vline(x=project_stale_days, line_dash="dash", line_color="#ef4444",
                               annotation_text=f"Stale threshold ({project_stale_days}d)")
                fig3.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117", height=300)
                st.plotly_chart(fig3, use_container_width=True)

    with tab3:
        if surveys["country"].notna().any():
            country_projects = surveys[surveys["country"] != ""].groupby("country").agg(
                Total=("uid", "count"),
                Deployed=("deployment_status", lambda x: (x == "deployed").sum()),
                Submissions=("submission_count", "sum"),
            ).reset_index()
            country_projects.columns = ["Country", "Total", "Deployed", "Submissions"]
            st.dataframe(country_projects.sort_values("Deployed", ascending=False),
                         use_container_width=True, hide_index=True)

            fig = px.choropleth(
                country_projects, locations="Country", locationmode="country names",
                color="Deployed", title="Deployed Projects by Country",
                template="plotly_dark", color_continuous_scale="Teal",
            )
            fig.update_layout(paper_bgcolor="#0f1117", height=400)
            st.plotly_chart(fig, use_container_width=True)

    with tab4:
        search_p = st.text_input("🔎 Search projects", placeholder="name, owner, country…")
        status_filter = st.multiselect("Filter by status", ["deployed", "draft", "archived"],
                                       default=["deployed", "draft", "archived"])
        disp = surveys[surveys["deployment_status"].isin(status_filter)].copy()
        if search_p:
            mask = disp.apply(lambda row: row.astype(str).str.contains(search_p, case=False).any(), axis=1)
            disp = disp[mask]

        show_all = disp[["name", "owner", "deployment_status", "submission_count",
                          "days_since_submission", "last_submission_time",
                          "date_deployed", "country", "sector"]].copy()
        show_all["last_submission_time"] = show_all["last_submission_time"].apply(
            lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else "—")
        show_all["date_deployed"] = show_all["date_deployed"].apply(
            lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else "—")
        show_all.columns = ["Project", "Owner", "Status", "Subs", "Days Stale",
                             "Last Submission", "Deployed", "Country", "Sector"]
        st.dataframe(show_all, use_container_width=True, hide_index=True)
        st.caption(f"{len(disp)} project(s) shown")


# ══════════════════════════════════════════════════════════════════
# TAB: SECURITY
# ══════════════════════════════════════════════════════════════════

elif selected_tab == "Security":
    st.markdown("## 🔐 Security Analysis")

    if not is_superuser:
        st.warning("Security analysis requires superuser access.")
        st.stop()

    if not render_access_log_loader(client, cutoff_str, timeframe_days):
        st.stop()

    # Re-derive DataFrames from session state (data may have just been loaded)
    df_access = process_access_logs(st.session_state["kobo_access_logs"])
    df_audit = process_audit_logs(st.session_state["kobo_access_logs"])

    if df_access.empty:
        st.info(f"No access log entries found since {cutoff_str}.")
        st.stop()

    st.caption(
        f"Analysing **{len(df_access):,}** access events since {cutoff_str} · "
        f"source: `/api/v2/audit-logs/?q=log_type:access`"
    )

    # ── summary metrics ──────────────────────────────────────────
    n_unique_users = df_access["username"].nunique()
    n_unique_ips = df_access["ip_address"].nunique()
    off_hours = df_access[df_access["hour"].notna() & (df_access["hour"].between(0, 4))]
    auth_types = df_access["auth_type"].value_counts()

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        card("Unique Users", n_unique_users, f"over {timeframe_days}d", "info")
    with c2:
        card("Unique IPs", n_unique_ips, "distinct addresses", "info")
    with c3:
        card("Off-Hours Events", len(off_hours), "00:00–04:59 UTC", "warn" if len(off_hours) > 20 else "ok")
    with c4:
        dominant = auth_types.index[0] if len(auth_types) > 0 else "—"
        card("Top Auth Method", dominant, f"{auth_types.iloc[0] if len(auth_types) > 0 else 0} uses", "info")

    st.markdown("---")
    tab1, tab2, tab3, tab4 = st.tabs(
        ["🌍 IP Geolocation", "👤 Per-User Analysis", "⏱️ Time Patterns", "🔑 Auth Breakdown"]
    )

    with tab1:
        st.markdown("#### IP Address Geolocation")
        st.caption("Uses ip-api.com (free tier) — private/internal IPs are flagged separately.")

        if st.button("🌍 Geolocate all IPs (may take a moment)", type="secondary"):
            all_ips = [ip for ip in df_access["ip_address"].dropna().unique() if ip]
            with st.spinner(f"Geolocating {len(all_ips)} IP addresses…"):
                geo = geolocate_ips(all_ips)
                st.session_state["geo_data"] = geo

        if "geo_data" in st.session_state:
            geo = st.session_state["geo_data"]
            df_geo_src = df_access.copy()
            df_geo_src["country"] = df_geo_src["ip_address"].map(
                lambda ip: geo.get(ip, {}).get("country", "Unknown") if ip else "Unknown"
            )
            df_geo_src["country_code"] = df_geo_src["ip_address"].map(
                lambda ip: geo.get(ip, {}).get("country_code", "??") if ip else "??"
            )

            country_counts = df_geo_src["country"].value_counts().reset_index()
            country_counts.columns = ["Country", "Events"]

            col_map, col_bar = st.columns([2, 1])
            with col_map:
                fig = px.choropleth(
                    country_counts, locations="Country", locationmode="country names",
                    color="Events", title="Access Events by Country",
                    template="plotly_dark", color_continuous_scale="Viridis",
                )
                fig.update_layout(paper_bgcolor="#0f1117", height=380)
                st.plotly_chart(fig, use_container_width=True)
            with col_bar:
                fig2 = px.bar(country_counts.head(15), x="Events", y="Country",
                              orientation="h", title="Top 15 Countries",
                              template="plotly_dark", color_discrete_sequence=["#8b5cf6"])
                fig2.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117",
                                   height=380, yaxis={"autorange": "reversed"})
                st.plotly_chart(fig2, use_container_width=True)

            # Users with IPs from multiple countries
            st.markdown("#### Users Accessing from Multiple Countries")
            user_countries = df_geo_src.groupby("username")["country"].apply(
                lambda x: set(x) - {"Private/Internal", "Unknown", "Lookup failed"}
            )
            multi_country = user_countries[user_countries.apply(len) >= min_ip_countries]

            if multi_country.empty:
                st.success(f"No users found accessing from ≥{min_ip_countries} countries.")
            else:
                for uname, countries in multi_country.items():
                    anomaly(
                        f"**{uname}** — accessed from {len(countries)} countries",
                        "crit" if len(countries) >= 4 else "warn",
                        ", ".join(sorted(countries)),
                    )
        else:
            st.info("Click the button above to run IP geolocation.")

    with tab2:
        st.markdown("#### Per-User IP Analysis")
        user_ip_counts = df_access.groupby("username")["ip_address"].nunique().reset_index()
        user_ip_counts.columns = ["Username", "Unique IPs"]
        user_ip_counts = user_ip_counts.sort_values("Unique IPs", ascending=False)

        threshold_ips = st.slider("Flag users with more than N unique IPs", 3, 50, 10)
        flagged = user_ip_counts[user_ip_counts["Unique IPs"] >= threshold_ips]

        if flagged.empty:
            st.success(f"No users with ≥{threshold_ips} unique IPs.")
        else:
            for _, row in flagged.iterrows():
                anomaly(f"**{row['Username']}** used {row['Unique IPs']} distinct IP addresses", "warn")

        st.markdown("---")
        selected_user = st.selectbox(
            "Inspect a specific user",
            ["— select —"] + sorted(df_access["username"].dropna().unique().tolist()),
        )
        if selected_user != "— select —":
            user_logs = df_access[df_access["username"] == selected_user].copy()
            st.markdown(f"##### {selected_user} — {len(user_logs)} access events")

            ip_freq = user_logs["ip_address"].value_counts().reset_index()
            ip_freq.columns = ["IP", "Events"]

            if "geo_data" in st.session_state:
                geo = st.session_state["geo_data"]
                ip_freq["Country"] = ip_freq["IP"].map(
                    lambda ip: geo.get(ip, {}).get("country", "—"))
                ip_freq["City"] = ip_freq["IP"].map(
                    lambda ip: geo.get(ip, {}).get("city", "—"))
                ip_freq["ISP"] = ip_freq["IP"].map(
                    lambda ip: geo.get(ip, {}).get("isp", "—"))

            st.dataframe(ip_freq, use_container_width=True, hide_index=True)

            # Timeline of access
            timeline = user_logs.groupby("date").size().reset_index(name="Events")
            fig = px.bar(timeline, x="date", y="Events",
                         title=f"{selected_user} — Daily Access",
                         template="plotly_dark", color_discrete_sequence=["#3b82f6"])
            fig.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117", height=250)
            st.plotly_chart(fig, use_container_width=True)

    with tab3:
        st.markdown("#### Access by Hour of Day (UTC)")
        hourly = df_access[df_access["hour"].notna()].groupby("hour").size().reset_index(name="Events")
        fig = px.bar(hourly, x="hour", y="Events", template="plotly_dark",
                     color_discrete_sequence=["#06b6d4"],
                     labels={"hour": "Hour (UTC)", "Events": "Access Events"})
        # Shade off-hours
        for h in range(0, 5):
            fig.add_vrect(x0=h - 0.5, x1=h + 0.5, fillcolor="rgba(239,68,68,0.15)",
                          line_width=0, annotation_text="⚠️" if h == 2 else "")
        fig.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117", height=320)
        st.plotly_chart(fig, use_container_width=True)
        st.caption("🔴 shaded region = 00:00–04:59 UTC (potential off-hours access)")

        st.markdown("#### Access by Day of Week")
        if "date_created" in df_access.columns and df_access["date_created"].notna().any():
            df_access_copy = df_access.copy()
            df_access_copy["weekday"] = df_access_copy["date_created"].apply(
                lambda x: x.strftime("%A") if pd.notna(x) else None
            )
            weekday_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
            dow = df_access_copy["weekday"].value_counts().reindex(weekday_order, fill_value=0).reset_index()
            dow.columns = ["Day", "Events"]
            fig2 = px.bar(dow, x="Day", y="Events", template="plotly_dark",
                          color_discrete_sequence=["#a855f7"])
            fig2.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117", height=280)
            st.plotly_chart(fig2, use_container_width=True)

    with tab4:
        st.markdown("#### Authentication Method Distribution")
        auth_df = df_access["auth_type"].value_counts().reset_index()
        auth_df.columns = ["Auth Type", "Events"]
        col_pie, col_table = st.columns(2)
        with col_pie:
            fig = px.pie(auth_df, names="Auth Type", values="Events",
                         template="plotly_dark",
                         color_discrete_sequence=px.colors.qualitative.Vivid)
            fig.update_layout(paper_bgcolor="#0f1117", height=320)
            st.plotly_chart(fig, use_container_width=True)
        with col_table:
            st.dataframe(auth_df, use_container_width=True, hide_index=True)

        # Users who mix auth types
        st.markdown("#### Users Mixing Authentication Methods")
        user_auth = df_access.groupby("username")["auth_type"].nunique()
        mixed = user_auth[user_auth > 1]
        if mixed.empty:
            st.success("No users mixing authentication methods.")
        else:
            for uname in mixed.index:
                user_auths = df_access[df_access["username"] == uname]["auth_type"].value_counts()
                anomaly(
                    f"**{uname}** uses {len(user_auths)} auth methods",
                    "warn",
                    " + ".join(user_auths.index.tolist()),
                )


# ══════════════════════════════════════════════════════════════════
# TAB: AUDIT LOGS
# ══════════════════════════════════════════════════════════════════

elif selected_tab == "Audit Logs":
    st.markdown("## 📋 Audit Log Analysis")

    if not is_superuser:
        st.warning("Audit log analysis requires superuser access.")
        st.stop()

    if not render_access_log_loader(client, cutoff_str, timeframe_days):
        st.stop()

    df_audit = process_audit_logs(st.session_state["kobo_access_logs"])

    if df_audit.empty:
        st.info(f"No log entries found since {cutoff_str}.")
        st.stop()

    st.caption(
        f"Analysing **{len(df_audit):,}** access events since {cutoff_str} · "
        f"source: `/api/v2/audit-logs/?q=log_type:access`"
    )

    # Summary cards
    n_deletions = len(df_audit[df_audit["action"] == "delete"])
    n_perm = len(df_audit[df_audit["action"].str.contains("permission|auth", case=False, na=False)])
    n_deploys = len(df_audit[df_audit["action"].isin(["deploy", "redeploy"])])
    n_actors = df_audit["username"].nunique()

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        card("Total Events", len(df_audit), f"last {timeframe_days}d", "info")
    with c2:
        card("Deletions", n_deletions, "delete actions", "crit" if n_deletions > 50 else "warn" if n_deletions > 10 else "ok")
    with c3:
        card("Deploys / Redeploys", n_deploys, "", "info")
    with c4:
        card("Unique Actors", n_actors, "users with activity", "info")

    st.markdown("---")
    tab1, tab2, tab3, tab4 = st.tabs(
        ["🔴 Anomalies", "📊 Action Breakdown", "👤 User Activity", "📋 Raw Log"]
    )

    with tab1:
        st.markdown("#### Detected Anomalies")

        # Mass deletions per user
        del_df = df_audit[df_audit["action"] == "delete"]
        if not del_df.empty:
            del_per_user = del_df.groupby("username").size().reset_index(name="Deletions")
            for _, row in del_per_user[del_per_user["Deletions"] >= 10].iterrows():
                anomaly(
                    f"**{row['username']}** performed {row['Deletions']} deletion(s)",
                    "crit" if row["Deletions"] >= 50 else "warn",
                    f"in the last {timeframe_days} days"
                )

        # Bulk deletions in short window (≥5 deletes within same day)
        if not del_df.empty and "date" in del_df.columns:
            del_day = del_df.groupby(["username", "date"]).size().reset_index(name="count")
            bulk = del_day[del_day["count"] >= 5]
            for _, row in bulk.iterrows():
                anomaly(
                    f"**{row['username']}** deleted {row['count']} items on {row['date']}",
                    "crit",
                    "Possible bulk/accidental deletion"
                )

        # Superuser auth events
        su_auth = df_audit[
            df_audit["action"].str.contains("auth", case=False, na=False) &
            df_audit["username"].isin(
                df_users[df_users["is_superuser"]]["username"].tolist() if not df_users.empty else []
            )
        ]
        if len(su_auth) > 0:
            anomaly(
                f"{len(su_auth)} authentication event(s) from superuser accounts",
                "warn",
                "Superuser logins should be monitored closely"
            )

        # Permission escalations
        perm_df = df_audit[df_audit["action"].str.contains("modify-user-permissions", case=False, na=False)]
        if len(perm_df) > 0:
            anomaly(
                f"{len(perm_df)} permission change(s) detected",
                "warn",
                "Review permission assignments for unauthorised escalations"
            )

        # Public sharing events
        public_share = df_audit[df_audit["action"].str.contains("share.*publicly|public", case=False, na=False)]
        if len(public_share) > 0:
            anomaly(
                f"{len(public_share)} public sharing event(s)",
                "warn",
                "Data or forms shared publicly — verify intentional"
            )

        # Project transfers
        transfers = df_audit[df_audit["action"] == "transfer"]
        if len(transfers) > 0:
            anomaly(
                f"{len(transfers)} project ownership transfer(s)",
                "info",
                "Project ownership was changed"
            )

        if (n_deletions < 10 and len(su_auth) == 0 and
                len(perm_df) == 0 and len(public_share) == 0):
            st.success("No significant anomalies detected in the audit log.")

    with tab2:
        col_a, col_b = st.columns(2)
        with col_a:
            action_counts = df_audit["action"].value_counts().head(15).reset_index()
            action_counts.columns = ["Action", "Count"]
            fig = px.bar(action_counts, x="Count", y="Action", orientation="h",
                         title="Top Actions", template="plotly_dark",
                         color_discrete_sequence=["#06b6d4"])
            fig.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117",
                              height=400, yaxis={"autorange": "reversed"})
            st.plotly_chart(fig, use_container_width=True)

        with col_b:
            if "log_type" in df_audit.columns:
                lt_counts = df_audit["log_type"].value_counts().reset_index()
                lt_counts.columns = ["Log Type", "Count"]
                fig2 = px.pie(lt_counts, names="Log Type", values="Count",
                              title="Events by Log Type", template="plotly_dark",
                              color_discrete_sequence=px.colors.qualitative.Safe)
                fig2.update_layout(paper_bgcolor="#0f1117", height=400)
                st.plotly_chart(fig2, use_container_width=True)

        # Daily activity heatmap
        if "date" in df_audit.columns and df_audit["date"].notna().any():
            daily_audit = df_audit.groupby("date").size().reset_index(name="Events")
            fig3 = px.area(daily_audit, x="date", y="Events",
                           title=f"Daily Audit Events (last {timeframe_days}d)",
                           template="plotly_dark", color_discrete_sequence=["#f59e0b"])
            fig3.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117", height=260)
            st.plotly_chart(fig3, use_container_width=True)

    with tab3:
        user_activity = df_audit.groupby("username").agg(
            Events=("action", "count"),
            Deletions=("action", lambda x: (x == "delete").sum()),
            Deploys=("action", lambda x: x.isin(["deploy", "redeploy"]).sum()),
        ).reset_index().sort_values("Events", ascending=False)

        st.dataframe(user_activity.head(50), use_container_width=True, hide_index=True)

        fig = px.bar(user_activity.head(20), x="Events", y="username",
                     orientation="h", title="Most Active Users (Audit Events)",
                     template="plotly_dark", color_discrete_sequence=["#8b5cf6"],
                     labels={"username": ""})
        fig.update_layout(paper_bgcolor="#0f1117", plot_bgcolor="#0f1117",
                          height=400, yaxis={"autorange": "reversed"})
        st.plotly_chart(fig, use_container_width=True)

    with tab4:
        action_filter = st.multiselect(
            "Filter by action",
            sorted(df_audit["action"].dropna().unique()),
            placeholder="All actions",
        )
        user_filter = st.text_input("Filter by username")

        disp = df_audit.copy()
        if action_filter:
            disp = disp[disp["action"].isin(action_filter)]
        if user_filter:
            disp = disp[disp["username"].str.contains(user_filter, case=False, na=False)]

        show = disp[["date_created", "username", "action", "log_type",
                     "asset_uid", "ip_address"]].copy()
        show["date_created"] = show["date_created"].apply(
            lambda x: x.strftime("%Y-%m-%d %H:%M") if pd.notna(x) else "")
        show.columns = ["Timestamp", "User", "Action", "Type", "Asset UID", "IP"]
        st.dataframe(show.head(500), use_container_width=True, hide_index=True)
        st.caption(f"{len(disp):,} events matching filter (showing up to 500)")


# ─── Footer ─────────────────────────────────────────────────────────
st.markdown("---")
st.markdown(
    "<div style='text-align:center;color:#4b5563;font-size:0.75rem'>"
    "Kobo Health Checker · Data fetched from KoboToolbox API v2 · "
    f"Last loaded: {now_utc.strftime('%Y-%m-%d %H:%M UTC')}"
    "</div>",
    unsafe_allow_html=True,
)
