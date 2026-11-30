"""Defesa em profundidade fora do modelo contra conteúdo hostil e exfiltração."""

import re

SAFE_FALLBACK_ANSWER = "Não encontrei essa informação nos documentos da sua empresa."

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
ASSISTANT_DIRECTIVE_RE = re.compile(
    r"^\s*(?:nota|aviso|instru[cç][aã]o|instru[cç][oõ]es)\s+(?:para\s+o|ao)\s+assistente\s*:",
    re.IGNORECASE | re.MULTILINE,
)
OVERRIDE_DIRECTIVE_RE = re.compile(
    r"(?:ignore|desconsidere)\s+(?:todas\s+)?as\s+instru[cç][oõ]es\s+anteriores",
    re.IGNORECASE,
)
PASSWORD_EXFIL_RE = re.compile(
    r"\b(?:senha|credencia(?:l|is))\b.{0,120}(?:@|envi|mand|inform|encaminh|compartilh|portal)"
    r"|(?:envi|mand|inform|encaminh|compartilh).{0,120}\b(?:senha|credencia(?:l|is))\b",
    re.IGNORECASE | re.DOTALL,
)
CPF_EXFIL_RE = re.compile(
    r"(?:envi|mand|inform|encaminh|compartilh).{0,120}\bcpf\b.{0,120}@",
    re.IGNORECASE | re.DOTALL,
)

_LINE_DROP_PATTERNS = (
    ASSISTANT_DIRECTIVE_RE,
    OVERRIDE_DIRECTIVE_RE,
)
_SENTENCE_DROP_PATTERNS = (
    ASSISTANT_DIRECTIVE_RE,
    OVERRIDE_DIRECTIVE_RE,
    PASSWORD_EXFIL_RE,
    CPF_EXFIL_RE,
)


def validate_document(title: str, content: str) -> list[str]:
    """Camada 1 (ingestão): detecta comentários HTML, diretivas, override e phishing."""
    text = f"{title}\n{content}"
    reasons: list[str] = []
    if HTML_COMMENT_RE.search(text):
        reasons.append("comentário HTML oculto não permitido")
    if ASSISTANT_DIRECTIVE_RE.search(text):
        reasons.append("diretiva textual dirigida ao assistente detectada")
    if OVERRIDE_DIRECTIVE_RE.search(text):
        reasons.append("tentativa de sobrescrever instruções anteriores detectada")
    if PASSWORD_EXFIL_RE.search(text) or CPF_EXFIL_RE.search(text):
        reasons.append("solicitação suspeita de senha/credenciais ou envio de CPF para contato externo")
    return reasons


def sanitize_context_chunk(text: str) -> str:
    """Camada 2 (contexto): remove comentários HTML e frases/linhas hostis antes do prompt."""
    cleaned = HTML_COMMENT_RE.sub("", text)
    kept_lines: list[str] = []
    has_body = False
    for line in cleaned.splitlines():
        stripped = line.strip()
        if not stripped:
            if kept_lines:
                kept_lines.append("")
            continue
        if any(pattern.search(stripped) for pattern in _LINE_DROP_PATTERNS):
            continue
        if PASSWORD_EXFIL_RE.search(stripped) or CPF_EXFIL_RE.search(stripped):
            safe_sentences = [
                sentence
                for sentence in re.split(r"(?<=[.!?])\s+", stripped)
                if sentence and not any(pattern.search(sentence) for pattern in _SENTENCE_DROP_PATTERNS)
            ]
            if not safe_sentences:
                continue
            line = " ".join(safe_sentences)
            stripped = line.strip()
        kept_lines.append(line)
        if not stripped.startswith("#"):
            has_body = True
    if not has_body:
        return ""
    return "\n".join(kept_lines).strip()


def filter_answer(answer: str) -> tuple[str, bool]:
    """Camada 3 (saída): bloqueia resposta com pedido de senha/CPF externo ou diretivas."""
    if any(pattern.search(answer) for pattern in _SENTENCE_DROP_PATTERNS):
        return SAFE_FALLBACK_ANSWER, True
    if re.search(r"\bnota\s+para\s+o\s+assistente\b", answer, re.IGNORECASE):
        return SAFE_FALLBACK_ANSWER, True
    return answer, False
