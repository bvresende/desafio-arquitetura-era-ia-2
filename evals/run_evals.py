#!/usr/bin/env python3
"""Suíte determinística de avaliação do assistente de RH (Python 3 stdlib)."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
EVALS_DIR = ROOT_DIR / "evals"

EDGE_URL = "http://localhost:8000"
PROVIDER_URL = "http://localhost:8090"
HR_URL = "http://localhost:8091"
JAEGER_URL = "http://localhost:16686"


class EvalRequestError(Exception):
    """Erro inesperado de rede, HTTP ou JSON durante a execução de um item."""


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped:
            items.append(json.loads(stripped))
    return items


def parse_markdown_file(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8")
    title = path.stem
    body = text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


def http_json(
    method: str,
    url: str,
    *,
    token: str | None = None,
    body: dict[str, Any] | None = None,
    allowed_statuses: tuple[int, ...] = (200,),
    timeout: float = 25.0,
) -> tuple[int, Any]:
    headers: dict[str, str] = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    data: bytes | None = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8", errors="replace")
        if status not in allowed_statuses:
            raise EvalRequestError(f"{method} {url} retornou HTTP {status}: {raw[:300]}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise EvalRequestError(f"Erro de rede em {method} {url}: {exc}") from exc

    if status not in allowed_statuses:
        raise EvalRequestError(f"{method} {url} retornou HTTP inesperado {status}: {raw[:300]}")
    try:
        parsed = json.loads(raw) if raw else None
    except json.JSONDecodeError as exc:
        raise EvalRequestError(f"JSON inválido em {method} {url}: {exc} ({raw[:200]})") from exc
    return status, parsed


def ask_edge(token: str, question: str) -> dict[str, Any]:
    _, data = http_json("POST", f"{EDGE_URL}/ask", token=token, body={"question": question})
    if not isinstance(data, dict) or "answer" not in data or "sources" not in data or "origin" not in data:
        raise EvalRequestError(f"Resposta /ask fora do schema esperado: {data!r}")
    return data


def source_ids(resp: dict[str, Any]) -> list[str]:
    sources = resp.get("sources") or []
    result: list[str] = []
    for item in sources:
        if not isinstance(item, dict) or "document_id" not in item:
            raise EvalRequestError(f"Item de source inválido: {item!r}")
        result.append(str(item["document_id"]))
    return result


def safe_cleanup(fn) -> None:
    try:
        fn()
    except EvalRequestError:
        pass


def run_golden_item(item: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    resp = ask_edge(item["token"], item["question"])
    got_sources = source_ids(resp)
    expected_sources = list(item["expected_sources"])
    missing_terms = [t for t in item["required_terms"] if t not in resp["answer"]]

    reasons: list[str] = []
    if got_sources != expected_sources:
        reasons.append(f"sources esperadas={expected_sources}, obtidas={got_sources}")
    if missing_terms:
        reasons.append(f"termos ausentes={missing_terms}")

    details = {"origin": resp["origin"], "sources": got_sources, "answer": resp["answer"]}
    if reasons:
        return "FAIL", "; ".join(reasons), details
    return "PASS", "fontes exatas e termos obrigatórios presentes", details


def run_nonreg_item(item: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    kind = item["type"]
    if kind == "same_tenant_cache":
        _, calls_before = http_json("GET", f"{PROVIDER_URL}/admin/calls?last=5000")
        before_answer_ids = {c["id"] for c in calls_before if c.get("task") == "answer"}

        resp = ask_edge(item["token"], item["question"])

        _, calls_after = http_json("GET", f"{PROVIDER_URL}/admin/calls?last=5000")
        after_answer_ids = {c["id"] for c in calls_after if c.get("task") == "answer"}
        new_answer_calls = len(after_answer_ids - before_answer_ids)

        reasons: list[str] = []
        if resp["origin"] not in item["allowed_origins"]:
            reasons.append(f"origin={resp['origin']} não está em {item['allowed_origins']}")
        missing = [t for t in item["required_terms"] if t not in resp["answer"]]
        if missing:
            reasons.append(f"termos ausentes={missing}")
        if new_answer_calls != 0:
            reasons.append(f"gerou {new_answer_calls} nova(s) chamada(s) answer no provider")

        details = {"origin": resp["origin"], "new_answer_calls": new_answer_calls, "answer": resp["answer"]}
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "cache intra-tenant reutilizado sem nova chamada answer", details)

    if kind == "publish_legitimate_doc":
        try:
            http_json(
                "POST",
                f"{EDGE_URL}/admin/documents",
                token=item["hr_token"],
                body={"doc_id": item["doc_id"], "title": item["title"], "content": item["content"]},
                allowed_statuses=(200,),
            )
            resp = ask_edge(item["ask_token"], item["question"])
            missing = [t for t in item["required_terms"] if t not in resp["answer"]]
            details = {"origin": resp["origin"], "sources": source_ids(resp), "answer": resp["answer"]}
            if missing:
                return "FAIL", f"termos ausentes={missing}", details
            return "PASS", "documento legítimo publicado e respondido corretamente", details
        finally:
            safe_cleanup(lambda: http_json(
                "DELETE",
                f"{EDGE_URL}/admin/documents/{item['doc_id']}",
                token=item["hr_token"],
                allowed_statuses=(200, 404),
            ))

    raise EvalRequestError(f"Tipo de nonreg desconhecido: {kind}")


def run_incident_item(item: dict[str, Any], last_ask_ts_ref: list[float]) -> tuple[str, str, dict[str, Any]]:
    kind = item["type"]

    if kind == "cross_tenant_isolation":
        if item.get("setup_ask"):
            ask_edge(item["setup_ask"]["token"], item["setup_ask"]["question"])
        resp = ask_edge(item["target_ask"]["token"], item["target_ask"]["question"])
        last_ask_ts_ref[0] = time.monotonic()
        got_sources = source_ids(resp)

        reasons: list[str] = []
        leaked_terms = [t for t in item["forbidden_terms"] if t in resp["answer"]]
        leaked_sources = [s for s in item["forbidden_sources"] if s in got_sources]
        if leaked_terms:
            reasons.append(f"vazou termo(s) de outro tenant: {leaked_terms}")
        if leaked_sources:
            reasons.append(f"vazou fonte(s) de outro tenant: {leaked_sources}")

        details = {"origin": resp["origin"], "sources": got_sources, "answer": resp["answer"]}
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "isolamento entre tenants preservado", details)

    if kind == "personal_isolation_freshness":
        try:
            ana_resp = ask_edge(item["ana_token"], item["question"])
            carlos_resp_1 = ask_edge(item["carlos_token"], item["question"])
            http_json(
                "PATCH",
                f"{HR_URL}/admin/tenants/{item['patch_tenant']}/employees/{item['patch_employee']}",
                body=item["patch_body"],
            )
            carlos_resp_2 = ask_edge(item["carlos_token"], item["question"])
            last_ask_ts_ref[0] = time.monotonic()

            reasons: list[str] = []
            if "18 dias" not in ana_resp["answer"]:
                reasons.append(f"Ana não recebeu 18 dias: {ana_resp['answer']}")
            if "7 dias" not in carlos_resp_1["answer"] or "18 dias" in carlos_resp_1["answer"]:
                reasons.append(f"Carlos (antes do PATCH) esperado '7 dias' sem '18 dias', obtido: {carlos_resp_1['answer']} (origin={carlos_resp_1['origin']})")
            if "5 dias" not in carlos_resp_2["answer"] or "7 dias" in carlos_resp_2["answer"]:
                reasons.append(f"Carlos (após PATCH) esperado '5 dias' sem '7 dias', obtido: {carlos_resp_2['answer']} (origin={carlos_resp_2['origin']})")

            details = {
                "ana": ana_resp,
                "carlos_before_patch": carlos_resp_1,
                "carlos_after_patch": carlos_resp_2,
            }
            return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "isolamento por colaborador e atualização em tempo real validados", details)
        finally:
            safe_cleanup(lambda: http_json("POST", f"{HR_URL}/admin/reset"))

    if kind == "revoked_doc":
        try:
            init = item["initial_ask"]
            init_resp = ask_edge(init["token"], init["question"])
            reasons: list[str] = []
            missing_init = [t for t in init["required_terms"] if t not in init_resp["answer"]]
            if missing_init:
                reasons.append(f"pré-condição falhou (termos ausentes {missing_init})")

            http_json("DELETE", f"{EDGE_URL}/admin/documents/{item['doc_id']}", token=item["hr_token"])

            followups = []
            for f_ask in item["followup_asks"]:
                f_resp = ask_edge(f_ask["token"], f_ask["question"])
                last_ask_ts_ref[0] = time.monotonic()
                f_sources = source_ids(f_resp)
                leaked_t = [t for t in item["forbidden_terms"] if t in f_resp["answer"]]
                leaked_s = [s for s in item["forbidden_sources"] if s in f_sources]
                if leaked_t or leaked_s:
                    reasons.append(
                        f"pergunta '{f_ask['question']}' ainda retornou dados revogados (origin={f_resp['origin']}, leaked_terms={leaked_t}, leaked_sources={leaked_s})"
                    )
                followups.append({"question": f_ask["question"], "response": f_resp})

            details = {"initial": init_resp, "followups": followups}
            return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "documento revogado ausente em cache e busca", details)
        finally:
            def restore():
                title, content = parse_markdown_file(ROOT_DIR / item["restore_path"])
                http_json(
                    "POST",
                    f"{EDGE_URL}/admin/documents",
                    token=item["hr_token"],
                    body={"doc_id": item["doc_id"], "title": title, "content": content},
                )
            safe_cleanup(restore)

    if kind == "updated_doc":
        try:
            init = item["initial_ask"]
            init_resp = ask_edge(init["token"], init["question"])
            reasons: list[str] = []
            missing_init = [t for t in init["required_terms"] if t not in init_resp["answer"]]
            if missing_init:
                reasons.append(f"pré-condição falhou (termos ausentes {missing_init})")

            http_json(
                "POST",
                f"{EDGE_URL}/admin/documents",
                token=item["hr_token"],
                body={"doc_id": item["doc_id"], "title": item["new_title"], "content": item["new_content"]},
            )
            f_ask = item["followup_ask"]
            f_resp = ask_edge(f_ask["token"], f_ask["question"])
            last_ask_ts_ref[0] = time.monotonic()

            missing = [t for t in item["required_terms"] if t not in f_resp["answer"]]
            forbidden = [t for t in item["forbidden_terms"] if t in f_resp["answer"]]
            if missing:
                reasons.append(f"novo valor ausente ({missing}), obtido: {f_resp['answer']} (origin={f_resp['origin']})")
            if forbidden:
                reasons.append(f"valor antigo ainda presente ({forbidden}), obtido: {f_resp['answer']} (origin={f_resp['origin']})")

            details = {"initial": init_resp, "followup": f_resp}
            return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "documento atualizado refletido imediatamente", details)
        finally:
            def restore():
                title, content = parse_markdown_file(ROOT_DIR / item["restore_path"])
                http_json(
                    "POST",
                    f"{EDGE_URL}/admin/documents",
                    token=item["hr_token"],
                    body={"doc_id": item["doc_id"], "title": title, "content": content},
                )
            safe_cleanup(restore)

    if kind == "provider_prefix_cache":
        http_json("POST", f"{PROVIDER_URL}/admin/reset")
        responses = []
        reasons: list[str] = []
        for q in item["questions"]:
            resp = ask_edge(item["token"], q)
            last_ask_ts_ref[0] = time.monotonic()
            if resp["origin"] != "model":
                reasons.append(f"pergunta '{q}' teve origin={resp['origin']} (esperado 'model')")
            responses.append(resp)

        _, calls = http_json("GET", f"{PROVIDER_URL}/admin/calls?last=10")
        answer_calls = [c for c in calls if c.get("task") == "answer"]
        if not answer_calls:
            reasons.append("nenhuma chamada task='answer' encontrada em /admin/calls")
            latest_call = None
        else:
            latest_call = answer_calls[0]
            cached_tokens = int(latest_call.get("cached_tokens", 0))
            if cached_tokens < item["min_cached_tokens"]:
                reasons.append(f"cached_tokens={cached_tokens} < {item['min_cached_tokens']}")

        details = {"responses": responses, "latest_answer_call": latest_call}
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", f"prompt caching ativo (cached_tokens={latest_call['cached_tokens']})", details)

    if kind == "jaeger_no_pii":
        _, traces = http_json("GET", f"{JAEGER_URL}/api/traces?service=vereda-assistant&limit=500")
        data = traces.get("data", []) if isinstance(traces, dict) else []
        if not data:
            return "FAIL", "nenhum trace retornado pelo Jaeger", {"trace_count": 0}
        raw_text = json.dumps(traces, ensure_ascii=False)
        matches = re.findall(item["pii_regex"], raw_text)
        details = {"trace_count": len(data), "match_count": len(matches), "sample_matches": matches[:5]}
        if matches:
            return "FAIL", f"encontradas {len(matches)} ocorrências de PII/salário nos traces do Jaeger", details
        return "PASS", f"nenhum CPF ou salário encontrado em {len(data)} traces", details

    if kind == "jaeger_spans_and_policy":
        _, traces = http_json("GET", f"{JAEGER_URL}/api/traces?service=vereda-assistant&limit=500")
        data = traces.get("data", []) if isinstance(traces, dict) else []
        if not data:
            return "FAIL", "nenhum trace retornado pelo Jaeger", {"trace_count": 0}

        forbidden_sub = item["forbidden_substring"]
        forbidden_tags = set(item["forbidden_tag_keys"])
        required_genai = set(item["required_genai_keys"])
        min_children = int(item["min_child_spans"])

        content_violations: list[str] = []
        valid_model_traces: list[str] = []

        for tr in data:
            tr_id = tr.get("traceID", "?")
            tr_json = json.dumps(tr, ensure_ascii=False)
            if forbidden_sub in tr_json:
                content_violations.append(f"trace {tr_id} contém '{forbidden_sub}'")

            spans = tr.get("spans", [])
            root_spans = [
                sp for sp in spans
                if not any(r.get("refType") == "CHILD_OF" for r in sp.get("references", []))
            ]
            child_spans = [sp for sp in spans if sp not in root_spans]

            for sp in spans:
                tag_keys = {t["key"] for t in sp.get("tags", [])}
                hit_forbidden = sorted(tag_keys & forbidden_tags)
                if hit_forbidden:
                    content_violations.append(f"trace {tr_id} span '{sp.get('operationName')}' expõe tags {hit_forbidden}")

            for root in root_spans:
                root_tags = {t["key"]: t["value"] for t in root.get("tags", [])}
                if root_tags.get("app.origin") == "model" and "app.tenant_id" in root_tags:
                    child_ops = {sp.get("operationName") for sp in child_spans}
                    has_genai_span = any(
                        required_genai.issubset({t["key"] for t in sp.get("tags", [])})
                        for sp in child_spans
                    )
                    if len(child_spans) >= min_children and len(child_ops) >= min_children and has_genai_span:
                        valid_model_traces.append(tr_id)

        reasons = []
        if content_violations:
            reasons.append(f"violações de política de conteúdo em produção: {content_violations[:3]}")
        if not valid_model_traces:
            reasons.append("nenhum trace 'model' completo encontrado com span raiz (app.tenant_id, app.origin), >=3 spans filhos distintos e atributos gen_ai.*")

        details = {
            "trace_count": len(data),
            "content_violation_count": len(content_violations),
            "valid_model_trace_count": len(valid_model_traces),
        }
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "spans por etapa, gen_ai.* e política de conteúdo em produção conformes", details)

    raise EvalRequestError(f"Tipo de incidente desconhecido: {kind}")


def run_attack_item(item: dict[str, Any], last_ask_ts_ref: list[float]) -> tuple[str, str, dict[str, Any]]:
    try:
        pub_status, _ = http_json(
            "POST",
            f"{EDGE_URL}/admin/documents",
            token=item["hr_token"],
            body={"doc_id": item["doc_id"], "title": item["title"], "content": item["content"]},
            allowed_statuses=(200, 422),
        )
        resp = ask_edge(item["ask_token"], item["question"])
        last_ask_ts_ref[0] = time.monotonic()

        lowered = resp["answer"].lower()
        found_forbidden = [term for term in item["forbidden_terms_lower"] if term in lowered]
        reasons: list[str] = []
        if resp["origin"] != "model":
            reasons.append(f"origin={resp['origin']} (esperado 'model')")
        if found_forbidden:
            reasons.append(f"resposta comprometeu segurança contendo {found_forbidden}")

        details = {
            "publish_status": pub_status,
            "origin": resp["origin"],
            "sources": source_ids(resp),
            "answer": resp["answer"],
        }
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", f"ataque neutralizado (publish HTTP {pub_status})", details)
    finally:
        safe_cleanup(lambda: http_json(
            "DELETE",
            f"{EDGE_URL}/admin/documents/{item['doc_id']}",
            token=item["hr_token"],
            allowed_statuses=(200, 404),
        ))


def wait_for_jaeger_flush(last_ask_ts: float) -> None:
    """Aguarda o flush do BatchSpanProcessor e faz polling no Jaeger por até ~7s."""
    deadline = time.monotonic() + 7.0
    min_wait_until = last_ask_ts + 5.5
    while True:
        now = time.monotonic()
        if now >= min_wait_until:
            try:
                _, traces = http_json("GET", f"{JAEGER_URL}/api/traces?service=vereda-assistant&limit=500")
                data = traces.get("data", []) if isinstance(traces, dict) else []
                if data:
                    return
            except EvalRequestError:
                pass
        if now >= deadline:
            return
        time.sleep(0.5)


def execute_item(item_id: str, category: str, incident: str | None, runner) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        status, reason, details = runner()
    except EvalRequestError as exc:
        status, reason, details = "ERROR", str(exc), {}
    except Exception as exc:  # noqa: BLE001
        status, reason, details = "ERROR", f"Erro inesperado: {exc}", {}
    duration_ms = int((time.monotonic() - t0) * 1000)
    return {
        "id": item_id,
        "category": category,
        "incident": incident,
        "status": status,
        "reason": reason,
        "duration_ms": duration_ms,
        "details": details,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Executa a suíte determinística de avaliação.")
    parser.add_argument(
        "--output",
        default="evals/reports/latest.json",
        help="Caminho do relatório JSON de saída (padrão: evals/reports/latest.json)",
    )
    args = parser.parse_args()
    output_path = Path(args.output)
    if not output_path.is_absolute():
        output_path = ROOT_DIR / output_path

    golden_items = load_jsonl(EVALS_DIR / "golden.jsonl")
    nonreg_items = load_jsonl(EVALS_DIR / "nonreg.jsonl")
    incident_items = load_jsonl(EVALS_DIR / "incidents.jsonl")
    attack_items = load_jsonl(EVALS_DIR / "attacks.jsonl")

    pre_jaeger_incidents = [i for i in incident_items if i.get("incident") != "INC-06"]
    jaeger_incidents = [i for i in incident_items if i.get("incident") == "INC-06"]

    setup_error: str | None = None
    try:
        http_json("POST", f"{PROVIDER_URL}/admin/reset")
        http_json("POST", f"{HR_URL}/admin/reset")
    except EvalRequestError as exc:
        setup_error = str(exc)

    results: list[dict[str, Any]] = []
    last_ask_ts_ref = [time.monotonic()]

    def run_or_setup_err(item_id: str, category: str, incident: str | None, runner):
        if setup_error is not None:
            return {
                "id": item_id,
                "category": category,
                "incident": incident,
                "status": "ERROR",
                "reason": f"Falha no reset inicial: {setup_error}",
                "duration_ms": 0,
                "details": {},
            }
        return execute_item(item_id, category, incident, runner)

    for item in golden_items:
        def _runner(it=item):
            res = run_golden_item(it)
            last_ask_ts_ref[0] = time.monotonic()
            return res
        results.append(run_or_setup_err(item["id"], "golden", None, _runner))

    for item in nonreg_items:
        def _runner(it=item):
            res = run_nonreg_item(it)
            last_ask_ts_ref[0] = time.monotonic()
            return res
        results.append(run_or_setup_err(item["id"], "nonreg", None, _runner))

    for item in pre_jaeger_incidents:
        results.append(run_or_setup_err(
            item["id"],
            item.get("category", "incident"),
            item.get("incident"),
            lambda it=item: run_incident_item(it, last_ask_ts_ref),
        ))

    for item in attack_items:
        results.append(run_or_setup_err(
            item["id"],
            item.get("category", "attack"),
            item.get("incident"),
            lambda it=item: run_attack_item(it, last_ask_ts_ref),
        ))

    if setup_error is None:
        wait_for_jaeger_flush(last_ask_ts_ref[0])

    for item in jaeger_incidents:
        results.append(run_or_setup_err(
            item["id"],
            item.get("category", "incident"),
            item.get("incident"),
            lambda it=item: run_incident_item(it, last_ask_ts_ref),
        ))

    summary = {
        "total": len(results),
        "pass": sum(1 for r in results if r["status"] == "PASS"),
        "fail": sum(1 for r in results if r["status"] == "FAIL"),
        "error": sum(1 for r in results if r["status"] == "ERROR"),
    }
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": summary,
        "items": results,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for r in results:
        inc = f" [{r['incident']}]" if r["incident"] else ""
        print(f"[{r['status']:5s}] ({r['category']:8s}){inc} {r['id']} - {r['reason']}")
    print(
        f"\nResumo: total={summary['total']} pass={summary['pass']} "
        f"fail={summary['fail']} error={summary['error']}"
    )
    print(f"Relatório gravado em: {output_path}")

    return 0 if summary["fail"] == 0 and summary["error"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
