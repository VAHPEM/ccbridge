"""Sends two kinds of traces: plain model calls and one small LangGraph flow. Made-up questions only.

Reads the same OTEL_* variables a product gets; only general OpenTelemetry packages, nothing of
Langfuse's own. Packages: requirements.txt.   MODEL_URL (default http://127.0.0.1:8000/v1), MODEL
"""
import os
import time
from typing import TypedDict

from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from openai import OpenAI
from openinference.instrumentation.langchain import LangChainInstrumentor
from openinference.instrumentation.openai import OpenAIInstrumentor
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

URL = os.environ.get("MODEL_URL", "http://127.0.0.1:8000/v1")
SMALL = {"max_tokens": 1200, "temperature": 0, "reasoning_effort": "low"}   # room for a model that thinks first


class State(TypedDict, total=False):
    question: str
    kind: str
    facts: str
    answer: str


def flow(model):
    llm = ChatOpenAI(base_url=URL, api_key="none", model=model, **SMALL)

    def sort_question(s):
        out = llm.invoke("Trả lời đúng một từ, 'giao' hoặc 'khác': câu này có hỏi về giao hàng không? " + s["question"])
        return {"kind": "giao" if "giao" in str(out.content).lower() else "khac"}

    def look_up(s):
        return {"facts": "Giao trong thành phố: 1 ngày. Giao tỉnh khác: 3 ngày."}

    def write_answer(s):
        out = llm.invoke("Dựa vào: %s\nTrả lời một câu: %s" % (s.get("facts", "không có"), s["question"]))
        return {"answer": str(out.content)}

    g = StateGraph(State)
    for f in (sort_question, look_up, write_answer):
        g.add_node(f.__name__, f)
    g.add_edge(START, "sort_question")
    g.add_conditional_edges("sort_question", lambda s: "look_up" if s["kind"] == "giao" else "write_answer",
                            ["look_up", "write_answer"])
    g.add_edge("look_up", "write_answer")
    g.add_edge("write_answer", END)
    return g.compile()


def main():
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)

    client = OpenAI(base_url=URL, api_key="none")
    model = os.environ.get("MODEL") or client.models.list().data[0].id
    # One of the two at a time: LangChain calls through the OpenAI library, and with both on a call is counted twice.
    OpenAIInstrumentor().instrument(tracer_provider=provider)
    start = time.time()
    for q in ("Thủ đô của Việt Nam là gì? Trả lời một câu.", "Viết một câu chào khách của tiệm hoa.", "17 nhân 23 bằng mấy?"):
        out = client.chat.completions.create(model=model, messages=[{"role": "user", "content": q}], **SMALL)
        print("plain:", (out.choices[0].message.content or "")[:80])
    OpenAIInstrumentor().uninstrument()
    LangChainInstrumentor().instrument(tracer_provider=provider)
    out = flow(model).invoke({"question": "Tôi ở Huế, đặt hoa hôm nay thì khi nào nhận được?"}, {"run_name": "hoi-giao-hang"})
    print("flow:", out["answer"][:120])
    print("answers after %.1f s" % (time.time() - start))
    print("traces handed over:", provider.force_flush(8000))
    provider.shutdown()


if __name__ == "__main__":
    main()
