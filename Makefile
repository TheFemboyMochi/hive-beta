PYTHON ?= .venv/bin/python
export PYTHONPATH := src

.PHONY: setup text voice app serve run test

setup:
	python3 -m venv .venv
	$(PYTHON) -m pip install -e .

text:
	$(PYTHON) -m jarvis --text

voice:
	$(PYTHON) -m jarvis --voice

app:
	$(PYTHON) -m jarvis window

serve:
	$(PYTHON) -m jarvis serve

run: text

test:
	$(PYTHON) -m unittest discover -s tests -v
