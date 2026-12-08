import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from telegram.error import TelegramError

import llm
from fontes import COURSE_FOLDERS, DOC_TITLES, FORM_TITLES, UNIVERSITY_WIDE_FORMS

logger = logging.getLogger(__name__)

DOCS_ROOT = Path(__file__).resolve().parent / "Documentos"
MAX_DOCUMENTS_PER_REQUEST = 3

_WANTS_DOCUMENT = re.compile(
    r"\b(me (manda|mande|envia|envie|passa|passe|da|de)|mand[ae]|envi[ae]|baixar|download|arquivo|pdf"
    r"|formulario|requerimento|modelo|anexo|termo|declaracao|ficha|regulamento|manual|ppc|fluxograma"
    r"|documento|estatuto|regimento)\b"
)

SELECT_PROMPT = """O aluno mandou uma mensagem ao assistente da UFC Russas. O bot pode enviar arquivos oficiais da lista abaixo.
Se o aluno pedir para receber, baixar, ver ou preencher um documento ou formulário, chame send_documents com até 3 ids da lista, os que melhor atendem o pedido.
Se ele só fizer uma pergunta sobre um assunto, sem pedir o arquivo, não chame a função. Responda apenas "nenhum" nesse caso.

Arquivos disponíveis (id: título):
{catalog}"""


@dataclass(frozen=True)
class Document:
    id: str
    filename: str
    title: str
    scope: str
    is_form: bool

    @property
    def path(self) -> Path:
        folder = COURSE_FOLDERS["es" if self.filename in UNIVERSITY_WIDE_FORMS else self.scope]
        return DOCS_ROOT / folder / self.filename


def _scope(filename: str) -> str:
    return "geral" if filename in UNIVERSITY_WIDE_FORMS else filename.split("_", 1)[0]


def _document(filename: str, title: str, is_form: bool) -> Document:
    # Stable short id: survives restarts, so old /documentos buttons keep working.
    doc_id = hashlib.sha1(filename.encode()).hexdigest()[:8]
    return Document(doc_id, filename, title, _scope(filename), is_form)


CATALOG: dict[str, Document] = {
    doc.id: doc
    for doc in [_document(name, title, False) for name, title in DOC_TITLES.items()]
    + [_document(name, title, True) for name, title in FORM_TITLES.items()]
}


def for_scope(scope: str) -> list[Document]:
    """Forms first, then the other documents, each alphabetically."""
    return sorted((d for d in CATALOG.values() if d.scope == scope), key=lambda d: (not d.is_form, d.title))


def available_to(course_prefix: str | None) -> list[Document]:
    if course_prefix is None:
        return list(CATALOG.values())
    return for_scope(course_prefix) + for_scope("geral")


def wants_document(text: str) -> bool:
    return bool(_WANTS_DOCUMENT.search(llm.normalize(text)))


SEND_TOOL = {
    "type": "function",
    "function": {
        "name": "send_documents",
        "description": "Envia ao aluno os arquivos oficiais escolhidos da lista.",
        "parameters": {
            "type": "object",
            "properties": {
                "ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "ids dos arquivos, no máximo 3.",
                }
            },
            "required": ["ids"],
        },
    },
}


async def select(user_text: str, course_prefix: str | None) -> list[Document]:
    options = available_to(course_prefix)
    catalog = "\n".join(f"{d.id}: {d.title}" for d in options)
    messages = [
        {"role": "system", "content": SELECT_PROMPT.format(catalog=catalog)},
        {"role": "user", "content": user_text},
    ]
    calls, provider = await llm.call_tool(messages, SEND_TOOL)
    if provider is None:
        return []
    allowed = {d.id: d for d in options}
    chosen = []
    for call in calls:
        for doc_id in call.get("ids") or []:
            doc = allowed.get(str(doc_id).strip())
            if doc and doc not in chosen:
                chosen.append(doc)
    return chosen[:MAX_DOCUMENTS_PER_REQUEST]


_telegram_file_ids: dict[str, str] = {}


async def send(message, doc: Document) -> bool:
    """Sends the file as a reply; reuses Telegram's file id after the first upload."""
    try:
        cached = _telegram_file_ids.get(doc.id)
        if cached:
            await message.reply_document(document=cached, caption=doc.title)
        else:
            with open(doc.path, "rb") as file:
                sent = await message.reply_document(document=file, filename=doc.filename, caption=doc.title)
            if getattr(sent, "document", None):
                _telegram_file_ids[doc.id] = sent.document.file_id
        return True
    except (TelegramError, OSError):
        logger.exception("Falha ao enviar o documento %s", doc.filename)
        await message.reply_text(f"Não consegui enviar \"{doc.title}\" agora. Tente de novo em instantes.")
        return False
