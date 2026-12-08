import asyncio
import json

import pytest

import documentos
import llm
from fakes import Recorder, completion, make_update, provider, tool_call

SEGUNDA_CHAMADA = "geral_formulario_requerimento-segunda-chamada_2022-05.pdf"


def run(coro):
    return asyncio.run(coro)


def doc_by_file(filename):
    return next(d for d in documentos.CATALOG.values() if d.filename == filename)


def test_every_catalog_file_exists_and_is_titled():
    assert len(documentos.CATALOG) == len({d.filename for d in documentos.CATALOG.values()})   # unique ids
    for doc in documentos.CATALOG.values():
        assert doc.path.exists(), doc.filename
        assert doc.title and len(doc.id) == 8
        assert doc.scope in {"cc", "es", "ec", "ep", "em", "geral"}


def test_personal_data_and_superseded_files_are_not_sendable():
    names = {d.filename for d in documentos.CATALOG.values()}
    assert not any(name.startswith("ep_declaracao") for name in names)
    assert not {"cc_ppc_2013.pdf", "es_ppc_2013.pdf", "es_formulario_requerimento-segunda-chamada_modelo-antigo.pdf",
                "es_plano_melhoria_2021.pdf", "ep_atividades-complementares_regulamento_2018.pdf"} & names


def test_university_wide_forms_are_available_to_every_course():
    trancamento = doc_by_file("es_formulario_requerimento-trancamento-total.pdf")
    assert trancamento.scope == "geral" and trancamento.path.parent.name == "Eng. Software"
    assert trancamento in documentos.available_to("ec")


def test_available_to_course_lists_forms_first_and_only_that_course():
    docs = documentos.available_to("cc")
    assert {d.scope for d in docs} == {"cc", "geral"}
    cc_docs = documentos.for_scope("cc")
    assert cc_docs[0].is_form and not cc_docs[-1].is_form


@pytest.mark.parametrize("text,expected", [
    ("me manda o requerimento de segunda chamada", True),
    ("tem o formulário de quebra de pré-requisito?", True),
    ("quero baixar o regulamento de TCC", True),
    ("pode me enviar o PPC?", True),
    ("quantas horas complementares preciso?", False),
    ("posso trancar o curso?", False),
])
def test_wants_document(text, expected):
    assert documentos.wants_document(text) is expected


def test_select_keeps_only_allowed_ids_up_to_three():
    segunda = doc_by_file(SEGUNDA_CHAMADA)
    cc_reg = doc_by_file("cc_atividades-complementares_regulamento_2019.pdf")
    es_only = doc_by_file("es_tcc_regulamento_2024.1.pdf")
    others = [d for d in documentos.for_scope("geral") if d not in (segunda,)][:3]
    ids = [segunda.id, "inventado", segunda.id, es_only.id, cc_reg.id] + [d.id for d in others]
    llm._providers = [provider("groq", [completion(tool_calls=[tool_call("send_documents", json.dumps({"ids": ids}))])])]
    chosen = run(documentos.select("me manda o requerimento de segunda chamada", "cc"))
    assert chosen[:2] == [segunda, cc_reg] and len(chosen) == 3
    assert es_only not in chosen                                   # other course's file is not offered
    catalog_sent = llm._providers[0]["client"].calls[0]["messages"][0]["content"]
    assert segunda.id in catalog_sent and es_only.id not in catalog_sent


def test_select_without_call_or_providers_returns_nothing():
    llm._providers = [provider("groq", [completion("nenhum")])]
    assert run(documentos.select("o que diz o regulamento sobre estágio?", "cc")) == []
    llm._providers = []
    assert run(documentos.select("me manda o PPC", "cc")) == []


def test_send_uploads_once_then_reuses_telegram_file_id():
    documentos._telegram_file_ids.clear()
    doc = doc_by_file(SEGUNDA_CHAMADA)
    recorder = Recorder()
    message = make_update(recorder).message
    assert run(documentos.send(message, doc)) is True
    assert run(documentos.send(message, doc)) is True
    first, second = [e for e in recorder.events if e[0] == "document"]
    assert first[2] == SEGUNDA_CHAMADA and first[3].endswith(SEGUNDA_CHAMADA)   # uploaded from disk
    assert second[3].startswith("TG-")                                          # reused file id
    assert first[1] == doc.title


def test_send_failure_tells_the_student():
    documentos._telegram_file_ids.clear()
    recorder = Recorder()
    recorder.fail_documents = True
    assert run(documentos.send(make_update(recorder).message, doc_by_file(SEGUNDA_CHAMADA))) is False
    assert recorder.sent and "Não consegui enviar" in recorder.sent[-1]
