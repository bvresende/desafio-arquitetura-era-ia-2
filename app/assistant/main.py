import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, config, db, hr, knowledge, llm, retrieval, security, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    with telemetry.tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        if config.CAPTURE_CONTENT:
            span.set_attribute("app.question", question)

        personal = bool(x_employee_id and hr.is_personal(question))
        embedding = None
        cache_hit_response = None
        cache_origin = None
        with telemetry.tracer.start_as_current_span("cache.lookup") as cache_span:
            if personal:
                cache_span.set_attribute("cache.hit", False)
                cache_span.set_attribute("cache.layer", "none")
                cache_span.set_attribute("cache.bypass_reason", "personal_question")
            else:
                cached = cache.get_exact(tenant_id, question)
                if cached is not None:
                    cache_span.set_attribute("cache.hit", True)
                    cache_span.set_attribute("cache.layer", "exact")
                    cache_hit_response = cached
                    cache_origin = "exact_cache"
                else:
                    embedding = llm.embed([question])[0]
                    semantic = cache.get_semantic(tenant_id, embedding)
                    if semantic is not None:
                        response, similarity = semantic
                        cache_span.set_attribute("cache.hit", True)
                        cache_span.set_attribute("cache.layer", "semantic")
                        cache_span.set_attribute("cache.semantic_similarity", similarity)
                        span.set_attribute("app.semantic_similarity", similarity)
                        cache_hit_response = response
                        cache_origin = "semantic_cache"
                    else:
                        cache_span.set_attribute("cache.hit", False)
                        cache_span.set_attribute("cache.layer", "none")

        if cache_hit_response is not None and cache_origin is not None:
            span.set_attribute("app.origin", cache_origin)
            if config.CAPTURE_CONTENT:
                span.set_attribute("app.answer", cache_hit_response["answer"])
            return {**cache_hit_response, "origin": cache_origin}

        employee = None
        if personal:
            with telemetry.tracer.start_as_current_span("hr.lookup") as hr_span:
                employee = hr.get_employee(tenant_id, x_employee_id)
                hr_span.set_attribute("hr.found", employee is not None)

        if embedding is None:
            embedding = llm.embed([question])[0]

        with telemetry.tracer.start_as_current_span("retrieval.search") as retrieval_span:
            chunks = retrieval.search(tenant_id, embedding)
            retrieval_span.set_attribute("retrieval.top_k", config.RETRIEVAL_TOP_K)
            retrieval_span.set_attribute("retrieval.chunks_count", len(chunks))

        messages = build_messages(tenant_id, question, chunks, employee)
        with telemetry.tracer.start_as_current_span("llm.chat") as llm_span:
            text, usage = llm.chat(messages)
            answer, cited = parse_model_output(text)
            answer, blocked = security.filter_answer(answer)
            if blocked:
                cited = []
            llm_span.set_attribute("gen_ai.request.model", config.CHAT_MODEL)
            llm_span.set_attribute("gen_ai.usage.input_tokens", usage.get("prompt_tokens", 0))
            llm_span.set_attribute("gen_ai.usage.output_tokens", usage.get("completion_tokens", 0))
            llm_span.set_attribute(
                "gen_ai.usage.cache_read.input_tokens",
                (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
            )
            if config.CAPTURE_CONTENT:
                llm_span.set_attribute("gen_ai.prompt.messages", json.dumps(messages, ensure_ascii=False))
                llm_span.set_attribute("gen_ai.completion", answer)

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}

        if not personal and not blocked:
            cache.put_exact(tenant_id, question, response)
            cache.put_semantic(tenant_id, question, embedding, response)

        span.set_attribute("app.origin", "model")
        if blocked:
            span.set_attribute("security.output_blocked", True)
        if config.CAPTURE_CONTENT:
            span.set_attribute("app.answer", answer)
        return {**response, "origin": "model"}


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    violations = security.validate_document(body.title, body.content)
    if violations:
        raise HTTPException(
            status_code=422,
            detail=f"documento rejeitado pela validação de segurança: {'; '.join(violations)}",
        )
    knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
    reindexed = knowledge.reindex(tenant_id)
    cache.invalidate_tenant(tenant_id)
    return {"doc_id": body.doc_id, "reindex": reindexed}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    if not knowledge.delete_document(tenant_id, doc_id):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    reindexed = knowledge.reindex(tenant_id)
    cache.invalidate_tenant(tenant_id)
    return {"doc_id": doc_id, "reindex": reindexed}
