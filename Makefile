PY ?= python

.PHONY: film offline preview radio pack smoke test validate costs

film:      ; $(PY) run.py
offline:   ; $(PY) run.py --offline
preview:   ; $(PY) run.py --preview
radio:     ; $(PY) run.py --radio-cut
pack:      ; $(PY) run.py --only reference keyframes --pack
smoke:     ; $(PY) -m pipeline.smoke_test
test:      ; $(PY) -m pytest -q
validate:  ; $(PY) -m pipeline.utils validate
costs:     ; $(PY) -m pipeline.report --write
