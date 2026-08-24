.PHONY: refresh fetch analyze build news signals intel serve

# Full strategic refresh: market data -> Fable 5 analysis -> static dashboard
refresh: fetch analyze build

fetch:
	python3 src/fetch_market_data.py

analyze:
	python3 src/run_analysis.py

build:
	python3 src/build_dashboard.py
	@echo "Dashboard rebuilt: dashboard/index.html"

# Live intel: poll RSS/news feeds -> classify + score -> signals.json
news:
	python3 src/fetch_news.py

signals:
	python3 src/analyze_news.py

intel: news signals

# The login-protected monitor app (http://localhost:8000)
serve:
	python3 src/app.py
