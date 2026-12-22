"""Structured evidence + safe rule-based Muse AI explanation layer.

Django calculates evidence.  This module never invents market numbers.
An external AI API may later rewrite the explanation from the same evidence;
its key must come from environment variable AI_API_KEY / OPENROUTER_API_KEY
and must never be stored in code, GitHub or chat.  The rule-based fallback
works without any API key.
"""

import os


def ai_api_configured():
    return bool(os.environ.get("AI_API_KEY") or os.environ.get("OPENROUTER_API_KEY"))


def build_evidence(item, events=None):
    """Build a JSON-safe evidence dict from a scanner item."""
    if not item:
        return {}
    company = item.get("company")
    plan = item.get("trade_plan") or {}
    broker = item.get("broker") or {}
    sleeping = item.get("sleeping") or {}
    return {
        "symbol": getattr(company, "symbol", item.get("symbol", "")),
        "name": getattr(company, "name", item.get("name", "")),
        "score": item.get("score"),
        "close": item.get("close"),
        "source": item.get("source", ""),
        "reasons": list(item.get("reasons") or []),
        "trade_plan": {
            "valid": bool(plan.get("valid")),
            "buy_low": plan.get("buy_low"),
            "buy_high": plan.get("buy_high"),
            "stop_loss": plan.get("stop_loss"),
            "target_1": plan.get("target_1"),
            "target_2": plan.get("target_2"),
            "rr_1": plan.get("rr_1"),
            "invalid_reasons": list(plan.get("invalid_reasons") or []),
        },
        "broker": {
            "top_buyer_code": broker.get("top_buyer_code"),
            "top_buyer_share": broker.get("top_buyer_share"),
            "top_seller_code": broker.get("top_seller_code"),
            "top_seller_share": broker.get("top_seller_share"),
            "adjusted_genuine_net": broker.get("adjusted_genuine_net"),
            "fake_flow_label": broker.get("fake_flow_label", ""),
        },
        "sleeping_stage": sleeping.get("stage", ""),
        "sleeping_score": sleeping.get("score"),
        "events": [
            {
                "title": getattr(e, "title", e.get("title", "") if isinstance(e, dict) else ""),
                "category": getattr(e, "category", e.get("category", "") if isinstance(e, dict) else ""),
                "impact": getattr(e, "impact", e.get("impact", "") if isinstance(e, dict) else ""),
                "verified": getattr(e, "verified", e.get("verified", False) if isinstance(e, dict) else False),
            }
            for e in (events or [])
        ],
    }


def explain_decision(evidence):
    """Return label, confidence, reasons, warnings and invalidation."""
    evidence = evidence or {}
    plan = evidence.get("trade_plan") or {}
    broker = evidence.get("broker") or {}
    score = evidence.get("score") or 0
    reasons = list(evidence.get("reasons") or [])
    warnings = []
    events = evidence.get("events") or []
    verified_negative = [e for e in events if e.get("verified") and e.get("impact") == "negative"]
    rumours = [e for e in events if not e.get("verified")]
    if rumours:
        warnings.append("Rumour/unverified news present — low trust, do not buy on rumour.")
    if verified_negative:
        warnings.append("Verified negative event/news present.")
    fake_label = (broker.get("fake_flow_label") or "").lower()
    if "bulk-created" in fake_label or "suspicious" in fake_label:
        warnings.append("Broker flow has suspicious bulk/pair churn — verify adjusted genuine flow.")
    adjusted = broker.get("adjusted_genuine_net")
    if adjusted is not None and adjusted < 0:
        warnings.append("Adjusted genuine broker flow is negative (distribution risk).")
    if not plan.get("valid"):
        label = "Avoid"
        confidence = "High" if plan.get("invalid_reasons") else "Medium"
        warnings.extend(plan.get("invalid_reasons") or ["No valid trade plan."])
    elif verified_negative or (adjusted is not None and adjusted < 0):
        label = "Wait"
        confidence = "Medium"
    elif score >= 70 and (plan.get("rr_1") or 0) >= 1.2:
        label = "Buy Watch"
        confidence = "Medium"
    elif score >= 55:
        label = "Wait"
        confidence = "Medium"
    else:
        label = "Avoid"
        confidence = "Medium"
    if evidence.get("sleeping_stage") in ("Waking Up", "Breakout"):
        reasons.append(f"Sleeping-stock stage: {evidence['sleeping_stage']} (probability, not guarantee).")
    return {
        "label": label,
        "confidence": confidence,
        "reasons": reasons[:6],
        "warnings": warnings,
        "invalidation": (
            "Idea is invalid if price closes below stop-loss, adjusted genuine broker flow turns to distribution, "
            "or verified negative news/event breaks support. Do not chase above buy range."
        ),
        "api_configured": ai_api_configured(),
        "note": "Rule-based Muse explanation from calculated evidence only. No profit is guaranteed.",
    }


def decide(item, events=None):
    evidence = build_evidence(item, events=events)
    return {"evidence": evidence, "decision": explain_decision(evidence)}
