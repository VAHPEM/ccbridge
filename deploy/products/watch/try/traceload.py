"""Sends made-up traces without a model: traceload.py RATE SECONDS. One trace = 1 flow, 2 steps, 2 model calls of about 4 KB.
Same OTEL_* variables as a product. Prints how many spans went out and the slowest hand-over in the product's own thread."""
import sys
import time

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

rate, seconds = float(sys.argv[1]), float(sys.argv[2])
provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
tracer = provider.get_tracer("traceload")
TEXT = "Khách hỏi về thời gian giao hàng ở Đà Nẵng. " * 45
n, worst, start = 0, 0.0, time.monotonic()
while time.monotonic() - start < seconds:
    t = time.monotonic()
    with tracer.start_as_current_span("tai-thu", attributes={"input.value": "câu hỏi %d" % n, "openinference.span.kind": "CHAIN"}):
        for step in ("tim", "tra-loi"):
            with tracer.start_as_current_span(step, attributes={"openinference.span.kind": "CHAIN"}):
                with tracer.start_as_current_span("goi-mo-hinh", attributes={
                        "openinference.span.kind": "LLM", "llm.model_name": "thu", "input.value": TEXT, "output.value": TEXT,
                        "llm.token_count.prompt": 900, "llm.token_count.completion": 200}):
                    pass
    worst = max(worst, time.monotonic() - t)
    n += 1
    time.sleep(max(0, start + n / rate - time.monotonic()))
print("traces %d, spans %d, slowest hand-over %.1f ms" % (n, n * 5, worst * 1000))
t = time.monotonic()
provider.shutdown()
print("shutdown took %.1f s" % (time.monotonic() - t))
