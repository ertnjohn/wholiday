# Wholiday — Budget-friendly smart trip planner

The user enters a budget, travel dates and an interest profile; Wholiday builds a day-by-day itinerary that never exceeds the budget. The plan includes meals, in-city transport and a hotel chosen to fit the route.

## Setup and run

```bash
pip install -r requirements.txt
python -m data.setup_city istanbul
streamlit run app/app.py
```

Without API keys the app runs with demo hotels. For real data, copy `.streamlit/secrets.toml.example` to `secrets.toml` and fill in `SERPAPI_API_KEY` (hotel data) and `ANTHROPIC_API_KEY` (review summaries).

## Tests

```bash
python -m pytest tests -q        # unit tests
python -m tests.scenarios        # scenario test (with demo hotels)
```

## Folders

| Folder | Contents |
|---|---|
| `app/` | Streamlit interface |
| `planner/` | Plan building, hotel selection, transport, validation |
| `data/` | Database, hotel source, city data (`data/istanbul/`) |
| `llm/` | Hotel review summaries |
| `logs/` | Plan logs |
| `tests/` | Tests |
