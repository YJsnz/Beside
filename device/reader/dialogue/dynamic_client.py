"""Bounded HTTPS client for context-grounded reader answers."""

from dataclasses import dataclass
import json

from contracts.reader_context import source_sentences
from ..sync import https_client as https
from .evidence import EvidenceMatch, RetrievalResult, RetrievalStatus
from .question_flow import (_assert_state_unchanged, _capture_reader_state, _verify_upload_binding,
                            coerce_upload_binding, source_delivery_id, UploadBindingError)
from .reader_context import capture_reader_context
from .remote_voice import RemoteVoiceSynthesizer


@dataclass(frozen=True)
class DynamicAnswerResult:
    status: str
    retrieval: RetrievalResult | None
    elapsed_ms: int
    voice: object = None


class DynamicAnswerClient:
    """Send one text-only request. No retries or automatic voice substitution."""

    def __init__(self, base_url, token_provider, *, timeout=6.0, opener=None, transport=None, delivery_id=None, voice_id=None):
        self.http = https.ReadingHttpsClient(base_url, token_provider, timeout=timeout, opener=opener, transport=transport)
        suffix = https.ENDPOINT_PATH
        self.http.endpoint_url = self.http.endpoint_url[:-len(suffix)] + "/v1/reader/answer"
        if delivery_id is not None and (not isinstance(delivery_id, str) or not delivery_id.strip()):
            raise https.ClientConfigurationError("invalid delivery_id")
        self.delivery_id = delivery_id
        self.voice_id = voice_id
        self.voice_synthesizer = RemoteVoiceSynthesizer(self.http, voice_id=voice_id) if voice_id is not None else None

    def ask(self, reader, binding, question):
        snapshot = _capture_reader_state(reader)
        binding = coerce_upload_binding(binding)
        _verify_upload_binding(binding, snapshot)
        try:
            delivery_id = source_delivery_id(binding, self.delivery_id)
        except UploadBindingError:
            raise https.RequestValidationError("conflicting reading sources") from None
        try:
            context = capture_reader_context(reader, question)
        except ValueError:
            raise https.RequestValidationError("invalid reader context") from None
        evidence = {item.segment_id: item.text for item in context.evidence}
        payload = {"profile_id": binding.profile_id, "pack_id": binding.pack_id,
                   "segment_id": snapshot.current_segment_id, "question_text": question,
                   "read_segment_ids": [sid for sid in evidence if sid != snapshot.current_segment_id][:64]}
        if self.voice_id is not None:
            if reader.manifest.get("narrationId") != self.voice_id:
                raise https.RequestValidationError("voice does not match reader")
            payload["voice_id"] = self.voice_id
        if binding.assignment_id is not None:
            payload["assignment_id"] = binding.assignment_id
        if delivery_id is not None:
            payload["delivery_id"] = delivery_id
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        headers = {"Authorization": "Bearer " + self.http._obtain_token(),
                   "Content-Type": "application/json", "Accept": "application/json"}
        body = self.http._send(headers, raw)
        _assert_state_unchanged(reader, snapshot)
        try:
            data = json.loads(body.decode("utf-8"), object_pairs_hook=https._unique_object,
                              parse_constant=https._reject_constant)
            required = {"status", "text", "citations", "elapsed_ms"}
            if (not isinstance(data, dict) or set(data) - {"answer_kind", "voice_ticket", "voice_id"} != required
                    or ("answer_kind" in data and data["answer_kind"] != "grounded_rewrite")
                    or data["status"] not in ("answered", "pending", "unavailable")
                    or type(data["elapsed_ms"]) is not int or not 0 <= data["elapsed_ms"] <= 120000
                    or not isinstance(data["citations"], list)):
                raise ValueError()
            if data["status"] != "answered":
                if data["text"] is not None or data["citations"] or set(data) & {"answer_kind", "voice_ticket", "voice_id"}:
                    raise ValueError()
                return DynamicAnswerResult(data["status"], None, data["elapsed_ms"])
            text, citations = data["text"], data["citations"]
            if (not isinstance(text, str) or not 1 <= len(text) <= 120 or len(citations) != 1
                    or not text.isprintable() or not text.strip() or text != text.strip()
                    or not isinstance(citations[0], str) or citations[0] not in evidence):
                raise ValueError()
            sid = citations[0]
            if "answer_kind" in data:
                quote, start = evidence[sid], 0
            else:
                if text not in source_sentences(evidence[sid]):
                    raise ValueError()
                quote, start = text, evidence[sid].index(text)
            match = EvidenceMatch("dynamic-" + sid, sid, snapshot.book_id, snapshot.edition_id,
                text, quote, start, start + len(quote), (), sid == snapshot.current_segment_id)
            retrieval = RetrievalResult(RetrievalStatus.ANSWERED, text, (match,), (text,))
            voice = None
            if set(data) & {"voice_ticket", "voice_id"}:
                if self.voice_synthesizer is None or not {"voice_ticket", "voice_id"} <= set(data):
                    raise ValueError()
                voice = self.voice_synthesizer.grant(data["voice_ticket"], data["voice_id"], snapshot, binding, retrieval)
            return DynamicAnswerResult("answered", retrieval, data["elapsed_ms"], voice)
        except (ValueError, TypeError, UnicodeError, RecursionError, KeyError):
            raise https.ResponseValidationError("invalid dynamic answer response") from None
