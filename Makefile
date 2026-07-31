.PHONY: refresh fetch analyze build

refresh: fetch analyze build

fetch:
	python3 src/fetch_market_data.py

analyze:
	python3 src/run_analysis.py

build:
	python3 src/build_dashboard.py
	@echo "Dashboard rebuilt: dashboard/index.html"
