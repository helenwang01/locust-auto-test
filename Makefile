PY ?= python3
LOCUST ?= locust

.PHONY: help
help:
	@echo "Targets: deps, run-tcp, run-ws, run-speech, docs-check"
	@echo "  run-tcp    singlechat longconn, --longconn-mode tcp"
	@echo "  run-ws     singlechat longconn, --longconn-mode websocket"
	@echo "  run-speech speech transcriptions locustfile (no QPS wrapper)"

.PHONY: deps
deps:
	$(PY) -m pip install -r requirements.txt

.PHONY: run-tcp
run-tcp:
	$(LOCUST) -f loadtests/longconn/locustfile_singlechat_online.py --headless -u 20 -r 1 -t 5m --longconn-mode tcp --csv=out/tcp --stop-timeout 30

.PHONY: run-ws
run-ws:
	$(LOCUST) -f loadtests/longconn/locustfile_singlechat_online.py --headless -u 20 -r 1 -t 5m --longconn-mode websocket --csv=out/ws --stop-timeout 30

.PHONY: run-speech
run-speech:
	$(LOCUST) -f loadtests/http/locustfile_speech_transcriptions.py --headless -u 20 -r 5 -t 5m --csv=out/speech_transcriptions

.PHONY: docs-check
docs-check:
	$(PY) scripts/tools/check_doc_links.py README.md docs agents skills loadtests pressure-console
