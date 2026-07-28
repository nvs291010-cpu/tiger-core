"""
Administrative Diagnostics — Permission Auditor

Consent-first local media verification and simulated endpoint telemetry for
authorized corporate SecOps operators. No external database; stdlib + Streamlit only.
"""

from __future__ import annotations

import hashlib
import html
from datetime import datetime, timedelta, timezone
from typing import Any

import streamlit as st
import streamlit.components.v1 as components


# ---------------------------------------------------------------------------
# Simulated corporate endpoint telemetry (in-memory only)
# ---------------------------------------------------------------------------

def _simulated_endpoints() -> list[dict[str, Any]]:
    return [
        {
            "id": "EP-1042",
            "hostname": "laptop-finance-07",
            "user": "a.chen",
            "camera": "Camera Disabled by Policy",
            "microphone": "Microphone Muted (Idle)",
            "compliant": True,
        },
        {
            "id": "EP-2188",
            "hostname": "conf-room-west-3",
            "user": "meeting-svc",
            "camera": "Camera Active for Video Calls",
            "microphone": "Microphone Active for Video Calls",
            "compliant": True,
        },
        {
            "id": "EP-3310",
            "hostname": "desk-ops-12",
            "user": "j.ortiz",
            "camera": "Camera Disabled by Policy",
            "microphone": "Microphone Active for Video Calls",
            "compliant": True,
        },
        {
            "id": "EP-4471",
            "hostname": "field-tablet-02",
            "user": "m.singh",
            "camera": "Hardware Not Reported",
            "microphone": "Access Explicitly Denied",
            "compliant": False,
        },
    ]


def _simulated_checkins(now: datetime | None = None) -> list[dict[str, str]]:
    """Deterministic mock feed of authorized asset update-token requests."""
    base = now or datetime.now(timezone.utc)
    assets = [
        ("EP-1042", "laptop-finance-07", "token refresh approved"),
        ("EP-2188", "conf-room-west-3", "security update token issued"),
        ("EP-3310", "desk-ops-12", "token refresh approved"),
        ("EP-1042", "laptop-finance-07", "heartbeat acknowledged"),
        ("EP-4471", "field-tablet-02", "token request queued (compliance review)"),
        ("EP-2188", "conf-room-west-3", "heartbeat acknowledged"),
        ("EP-3310", "desk-ops-12", "security update token issued"),
        ("EP-2188", "conf-room-west-3", "token refresh approved"),
    ]
    feed: list[dict[str, str]] = []
    for index, (endpoint_id, hostname, event) in enumerate(assets):
        stamp = base - timedelta(minutes=3 * index + 1)
        digest = hashlib.sha256(f"{endpoint_id}:{stamp.isoformat()}".encode()).hexdigest()[:10]
        feed.append(
            {
                "time": stamp.strftime("%H:%M:%S UTC"),
                "endpoint": endpoint_id,
                "hostname": hostname,
                "event": event,
                "token_ref": f"tok_{digest}",
            }
        )
    return feed


# ---------------------------------------------------------------------------
# Sandboxed media consent component (camera + microphone via getUserMedia)
# ---------------------------------------------------------------------------

_MEDIA_COMPONENT_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <style>
    :root {
      --ink: #1c1917;
      --muted: #57534e;
      --line: rgba(68, 64, 60, 0.16);
      --ok: #15803d;
      --ok-bg: #dcfce7;
      --bad: #b91c1c;
      --bad-bg: #fee2e2;
      --idle: #78716c;
      --idle-bg: #f5f5f4;
      --accent: #0f766e;
      --accent-hover: #0d9488;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "Segoe UI", "IBM Plex Sans", system-ui, sans-serif;
      color: var(--ink);
      background: transparent;
    }
    .shell {
      border: 1px solid var(--line);
      border-radius: 16px;
      padding: 1.1rem 1.15rem 1.2rem;
      background: rgba(255, 255, 255, 0.92);
    }
    .title {
      font-size: 1.02rem;
      font-weight: 700;
      margin: 0 0 0.25rem 0;
    }
    .hint {
      margin: 0 0 0.95rem 0;
      color: var(--muted);
      font-size: 0.88rem;
      line-height: 1.45;
    }
    .row {
      display: flex;
      flex-wrap: wrap;
      gap: 0.55rem;
      align-items: center;
      margin-bottom: 0.85rem;
    }
    button#testBtn {
      appearance: none;
      border: none;
      border-radius: 10px;
      background: var(--accent);
      color: #fff;
      font-weight: 700;
      font-size: 0.92rem;
      padding: 0.65rem 1.05rem;
      cursor: pointer;
    }
    button#testBtn:hover { background: var(--accent-hover); }
    button#testBtn:disabled {
      opacity: 0.65;
      cursor: wait;
    }
    button#stopBtn {
      appearance: none;
      border: 1px solid var(--line);
      border-radius: 10px;
      background: #fff;
      color: var(--ink);
      font-weight: 600;
      font-size: 0.88rem;
      padding: 0.6rem 0.95rem;
      cursor: pointer;
    }
    .badges {
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      margin-bottom: 0.85rem;
    }
    .badge {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      border-radius: 999px;
      padding: 0.35rem 0.75rem;
      font-size: 0.78rem;
      font-weight: 700;
      letter-spacing: 0.02em;
      border: 2px solid transparent;
    }
    .badge.idle {
      background: var(--idle-bg);
      color: var(--idle);
      border-color: #d6d3d1;
    }
    .badge.ok {
      background: var(--ok-bg);
      color: var(--ok);
      border-color: #16a34a;
    }
    .badge.bad {
      background: var(--bad-bg);
      color: var(--bad);
      border-color: #dc2626;
    }
    .preview-wrap {
      display: grid;
      grid-template-columns: 1fr;
      gap: 0.65rem;
    }
    video#preview {
      width: 100%;
      max-height: 180px;
      background: #0c0a09;
      border-radius: 12px;
      object-fit: cover;
      display: none;
    }
    video#preview.active { display: block; }
    .status-line {
      font-size: 0.86rem;
      color: var(--muted);
      min-height: 1.25rem;
    }
    .consent-note {
      margin-top: 0.75rem;
      font-size: 0.78rem;
      color: var(--muted);
      line-height: 1.4;
    }
  </style>
</head>
<body>
  <div class="shell">
    <p class="title">Local Media Verification Hub</p>
    <p class="hint">
      Click the button below to request <strong>explicit browser consent</strong> for
      camera and microphone access. Streams stay in this sandboxed frame and are
      stopped when you end the test.
    </p>

    <div class="row">
      <button id="testBtn" type="button">Test Local Media Interface</button>
      <button id="stopBtn" type="button" hidden>Stop &amp; Release Hardware</button>
    </div>

    <div class="badges" aria-live="polite">
      <span id="camBadge" class="badge idle">Camera: Awaiting Consent</span>
      <span id="micBadge" class="badge idle">Microphone: Awaiting Consent</span>
    </div>

    <div class="preview-wrap">
      <video id="preview" playsinline muted></video>
      <div id="status" class="status-line">No media session active.</div>
    </div>

    <p class="consent-note">
      Permissions are handled by your browser. Denying access is logged as
      &ldquo;Access Explicitly Denied.&rdquo; This demo never uploads audio or video.
    </p>
  </div>

  <script>
    (function () {
      "use strict";

      var testBtn = document.getElementById("testBtn");
      var stopBtn = document.getElementById("stopBtn");
      var camBadge = document.getElementById("camBadge");
      var micBadge = document.getElementById("micBadge");
      var preview = document.getElementById("preview");
      var statusEl = document.getElementById("status");
      var activeStream = null;

      function setBadge(el, state, label) {
        el.className = "badge " + state;
        el.textContent = label;
      }

      function stopTracks() {
        if (activeStream) {
          activeStream.getTracks().forEach(function (track) {
            track.stop();
          });
          activeStream = null;
        }
        preview.srcObject = null;
        preview.classList.remove("active");
        stopBtn.hidden = true;
        testBtn.disabled = false;
      }

      stopBtn.addEventListener("click", function () {
        stopTracks();
        statusEl.textContent = "Hardware released. Consent state retained in badges above.";
      });

      testBtn.addEventListener("click", async function () {
        stopTracks();
        testBtn.disabled = true;
        statusEl.textContent = "Waiting for browser permission prompt…";
        setBadge(camBadge, "idle", "Camera: Requesting…");
        setBadge(micBadge, "idle", "Microphone: Requesting…");

        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
          setBadge(camBadge, "bad", "Camera: API Unavailable");
          setBadge(micBadge, "bad", "Microphone: API Unavailable");
          statusEl.textContent = "This browser does not expose getUserMedia in this context.";
          testBtn.disabled = false;
          return;
        }

        var camOk = false;
        var micOk = false;

        try {
          activeStream = await navigator.mediaDevices.getUserMedia({
            video: true,
            audio: true
          });

          activeStream.getVideoTracks().forEach(function (track) {
            if (track.readyState === "live") camOk = true;
          });
          activeStream.getAudioTracks().forEach(function (track) {
            if (track.readyState === "live") micOk = true;
          });

          if (camOk) {
            setBadge(camBadge, "ok", "Camera: Hardware Verified Operational");
          } else {
            setBadge(camBadge, "bad", "Camera: Access Explicitly Denied");
          }
          if (micOk) {
            setBadge(micBadge, "ok", "Microphone: Hardware Verified Operational");
          } else {
            setBadge(micBadge, "bad", "Microphone: Access Explicitly Denied");
          }

          preview.srcObject = activeStream;
          preview.classList.add("active");
          await preview.play().catch(function () {});
          stopBtn.hidden = false;
          statusEl.textContent =
            "Consent granted. Local preview only — tracks will stop when you release hardware.";
        } catch (err) {
          var name = (err && err.name) ? String(err.name) : "Error";
          var denied =
            name === "NotAllowedError" ||
            name === "PermissionDeniedError" ||
            name === "SecurityError";

          if (denied) {
            setBadge(camBadge, "bad", "Camera: Access Explicitly Denied");
            setBadge(micBadge, "bad", "Microphone: Access Explicitly Denied");
            statusEl.textContent =
              "Access Explicitly Denied by the user or browser policy.";
          } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
            setBadge(camBadge, "bad", "Camera: No Device Found");
            setBadge(micBadge, "bad", "Microphone: No Device Found");
            statusEl.textContent = "No camera/microphone hardware was detected.";
          } else {
            setBadge(camBadge, "bad", "Camera: Verification Failed");
            setBadge(micBadge, "bad", "Microphone: Verification Failed");
            statusEl.textContent = "Media test failed (" + name + ").";
          }
          testBtn.disabled = false;
        }
      });
    })();
  </script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------

def _inject_css() -> None:
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Sora:wght@600;700&family=IBM+Plex+Sans:wght@400;500;600&display=swap');

        #MainMenu, footer {visibility: hidden;}

        .stApp {
            background:
                radial-gradient(ellipse 70% 40% at 0% 0%, rgba(15, 118, 110, 0.10), transparent 55%),
                linear-gradient(165deg, #f4f6f5 0%, #eef1f0 50%, #e8eceb 100%);
            font-family: 'IBM Plex Sans', sans-serif;
            color: #1c1917;
        }

        .block-container { padding-top: 1.6rem; padding-bottom: 2.5rem; }

        h1, h2, h3, .dash-title {
            font-family: 'Sora', sans-serif;
        }

        .dash-header {
            margin-bottom: 1.25rem;
        }

        .dash-title {
            font-size: clamp(1.55rem, 3vw, 2rem);
            font-weight: 700;
            letter-spacing: -0.03em;
            margin: 0 0 0.35rem 0;
            color: #0f172a;
        }

        .dash-sub {
            color: #57534e;
            margin: 0;
            max-width: 42rem;
            line-height: 1.5;
            font-size: 0.98rem;
        }

        .endpoint-card {
            background: rgba(255,255,255,0.88);
            border: 1px solid rgba(68,64,60,0.12);
            border-radius: 14px;
            padding: 0.85rem 0.95rem;
            margin-bottom: 0.65rem;
        }

        .endpoint-id {
            font-size: 0.72rem;
            font-weight: 700;
            letter-spacing: 0.06em;
            text-transform: uppercase;
            color: #0f766e;
            margin-bottom: 0.2rem;
        }

        .endpoint-host {
            font-family: 'Sora', sans-serif;
            font-weight: 700;
            font-size: 0.98rem;
            margin-bottom: 0.45rem;
        }

        .hw-line {
            font-size: 0.86rem;
            color: #44403c;
            margin: 0.2rem 0;
        }

        .tag {
            display: inline-block;
            font-size: 0.7rem;
            font-weight: 700;
            padding: 0.2rem 0.55rem;
            border-radius: 999px;
            margin-top: 0.45rem;
        }

        .tag-ok { background: #dcfce7; color: #15803d; }
        .tag-bad { background: #fee2e2; color: #b91c1c; }

        .feed-item {
            background: rgba(255,255,255,0.75);
            border: 1px solid rgba(68,64,60,0.10);
            border-radius: 12px;
            padding: 0.7rem 0.8rem;
            margin-bottom: 0.55rem;
        }

        .feed-time {
            font-size: 0.72rem;
            color: #78716c;
            font-weight: 600;
        }

        .feed-main {
            font-size: 0.88rem;
            color: #1c1917;
            margin: 0.2rem 0;
            font-weight: 600;
        }

        .feed-meta {
            font-size: 0.78rem;
            color: #57534e;
        }

        section[data-testid="stSidebar"] {
            background: #f8faf9;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _render_telemetry(endpoints: list[dict[str, Any]]) -> None:
    total = len(endpoints)
    compliant = sum(1 for e in endpoints if e["compliant"])
    cam_policy = sum(1 for e in endpoints if "Disabled by Policy" in e["camera"])
    mic_active = sum(1 for e in endpoints if "Active for Video Calls" in e["microphone"])

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Corporate Endpoints", str(total))
    c2.metric("Policy Compliant", f"{compliant}/{total}")
    c3.metric("Camera Locked by Policy", str(cam_policy))
    c4.metric("Mic Active (Calls)", str(mic_active))

    st.markdown("##### Endpoint hardware compliance")
    cols = st.columns(2)
    for index, endpoint in enumerate(endpoints):
        tag_class = "tag-ok" if endpoint["compliant"] else "tag-bad"
        tag_label = "Compliant" if endpoint["compliant"] else "Needs Review"
        card = f"""
        <div class="endpoint-card">
          <div class="endpoint-id">{html.escape(endpoint["id"])} · {html.escape(endpoint["user"])}</div>
          <div class="endpoint-host">{html.escape(endpoint["hostname"])}</div>
          <p class="hw-line">📷 {html.escape(endpoint["camera"])}</p>
          <p class="hw-line">🎙️ {html.escape(endpoint["microphone"])}</p>
          <span class="tag {tag_class}">{tag_label}</span>
        </div>
        """
        with cols[index % 2]:
            st.markdown(card, unsafe_allow_html=True)


def _render_feed(feed: list[dict[str, str]]) -> None:
    st.markdown("### Simulation Feed")
    st.caption(
        "Authorized assets checking in for security update tokens. "
        "Simulated in-memory events — no database."
    )
    for item in feed:
        st.markdown(
            f"""
            <div class="feed-item">
              <div class="feed-time">{html.escape(item["time"])}</div>
              <div class="feed-main">{html.escape(item["endpoint"])} · {html.escape(item["hostname"])}</div>
              <div class="feed-meta">{html.escape(item["event"])}</div>
              <div class="feed-meta">Token ref: <code>{html.escape(item["token_ref"])}</code></div>
            </div>
            """,
            unsafe_allow_html=True,
        )


def main() -> None:
    st.set_page_config(
        page_title="Permission Auditor",
        page_icon="🛡️",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    _inject_css()

    endpoints = _simulated_endpoints()
    feed = _simulated_checkins()

    with st.sidebar:
        _render_feed(feed)
        st.divider()
        st.caption(
            "Admin diagnostics only. Use on managed browsers and authorized "
            "corporate endpoints. Media tests require explicit user consent."
        )

    st.markdown(
        """
        <div class="dash-header">
          <h1 class="dash-title">🛡️ Administrative Diagnostics</h1>
          <p class="dash-sub">
            Permission Auditor — review simulated endpoint hardware compliance and
            verify local camera/microphone consent handling before security workflows.
          </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.markdown("### Device Telemetry Overview")
    _render_telemetry(endpoints)

    st.markdown("---")
    st.markdown("### Local Media Verification")
    st.caption(
        "Sandboxed browser component. Press **Test Local Media Interface** to trigger "
        "the native permission prompt. Results appear as high-contrast badges inside the card."
    )

    components.html(_MEDIA_COMPONENT_HTML, height=420, scrolling=False)

    st.info(
        "If the browser blocks media inside the embedded frame, allow camera and "
        "microphone for this site, or re-run the test after granting access at the "
        "browser permission prompt."
    )


if __name__ == "__main__":
    main()
