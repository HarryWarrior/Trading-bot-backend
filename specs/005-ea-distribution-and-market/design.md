# 005 — EA distribution, MQL5 Market and selling (design)

- **Status:** draft (stub; designed after 002 works end to end)
- **Date:** 2026-11-24 (updated 2026-11-25)
- **Depends on:** 002 (EA bridge), 003 (bot, optional), 006 (ML/ONNX EAs, optional)

## 1. Intent

Turn the working EA from 002 into a polished product other traders can install and, later, buy: signed
builds, versioning and auto-update notice, publishing on the MQL5 Market, licensing and billing. Also
support distributing ML-powered EAs from [006](../006-ml-strategy-lab/design.md) via embedded native
MQL5 ONNX resources (zero DLLs).

## 2. To research before designing

- MQL5 Market rules for EAs that call external servers (WebRequest allowed? review requirements).
- Code signing / `.ex5` protection, license-key validation, per-account locking.
- **Embedded ONNX models in `.ex5`:** packaging validated `.onnx` artifacts as MQL5 `#resource` (`OnnxCreateFromBuffer` / `OnnxRun`, zero external DLLs, `zipmap=False` + scaler inside model pipeline; ref `Anaswar-ash/MT5-PY-AI-Tbot` conceptual study in `trading-ai-lab/docs/repos/MT5-PY-AI-Tbot.md`).
- Billing options (own Stripe/MercadoPago vs. MQL5 Market sales).
- Broker/prop-firm policies on third-party EAs.

## 3. Open questions

- Pricing model, support obligations, whether the web SaaS and the Market EA are sold together.
- Whether ONNX strategy EAs are distributed as compiled `.ex5` artifacts per strategy version (`003` + `006`) or kept internal to managed deployments.

Carried over from 002: DST-correct deal times (server-timezone rule, ideally converted server-side) before opening the EA to other users.
