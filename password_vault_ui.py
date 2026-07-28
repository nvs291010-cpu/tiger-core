"""HTML visuals for password entropy on the Media Grid Canvas."""

from __future__ import annotations

from html import escape
from typing import Any


def _bar(score: int) -> str:
    filled = max(0, min(4, score)) + 1
    cells = []
    colors = ("#ef4444", "#f97316", "#eab308", "#84cc16", "#22c55e")
    for i in range(5):
        color = colors[i] if i <= score else "#1e293b"
        cells.append(
            f"<div style='flex:1;height:18px;background:{color};margin:0 2px;border:1px solid #0ea5e9;'></div>"
        )
    return f"<div style='display:flex;width:100%;max-width:420px;'>{''.join(cells)}</div>"


def password_analysis_to_visuals(analysis: dict[str, Any]) -> list[dict[str, Any]]:
    score = int(analysis.get("score", 0))
    labels = analysis.get("score_label") or "Unknown"
    offline = escape(str(analysis.get("crack_time_offline") or "—"))
    online = escape(str(analysis.get("crack_time_online") or "—"))
    guesses = escape(str(analysis.get("guesses_log10") or "—"))
    warnings = analysis.get("feedback", {}).get("warning") or ""
    suggestions = analysis.get("feedback", {}).get("suggestions") or []
    if isinstance(suggestions, str):
        suggestions = [suggestions]
    sug_html = "".join(f"<li>{escape(str(s))}</li>" for s in suggestions[:5])
    warn_html = escape(warnings) if warnings else "None"

    html = f"""
    <html><body style="background:#050810;color:#e0f2fe;font-family:Consolas,monospace;padding:12px;">
    <h2 style="color:#22d3ee;letter-spacing:0.08em;">PASSWORD ENTROPY HUD</h2>
    <p><b>zxcvbn score:</b> {score}/4 — {escape(str(labels))}</p>
    {_bar(score)}
    <p style="margin-top:14px;"><b>Estimated crack time (offline slow hash):</b> {offline}</p>
    <p><b>Estimated crack time (online throttled):</b> {online}</p>
    <p><b>Guesses (log10):</b> {guesses}</p>
    <p><b>Warning:</b> {warn_html}</p>
    <ul>{sug_html or '<li>No suggestions</li>'}</ul>
    </body></html>
    """
    return [{"type": "html", "html": html, "title": "Entropy Metrics"}]


def password_analysis_spoken_summary(analysis: dict[str, Any]) -> str:
    score = int(analysis.get("score", 0))
    label = analysis.get("score_label") or "unknown"
    offline = analysis.get("crack_time_offline") or "unknown duration"
    warning = (analysis.get("feedback") or {}).get("warning") or ""
    base = f"Password strength score {score} out of 4, rated {label}. Estimated offline crack time: {offline}."
    if warning:
        base += f" Warning: {warning}"
    elif score >= 3:
        base += " This password is strong."
    elif score <= 1:
        base += " This password is weak; consider generating a longer random passphrase."
    return base
