.PHONY: refresh fetch analyze build pitch-app screen test

refresh: fetch analyze build

fetch:
	python3 src/fetch_market_data.py

analyze:
	python3 src/run_analysis.py

build:
	python3 src/build_dashboard.py
	@echo "Dashboard rebuilt: dashboard/index.html"

pitch-app:
	python3 src/pitch_app.py

# Headless screen of a single pitch document: make screen DECK=path/to/deck.pptx
screen:
	python3 src/analyze_pitch.py $(DECK)

test:
	python3 tests/test_pitch_screener.py
