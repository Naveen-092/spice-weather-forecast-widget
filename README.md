# Spice Software Studio India - Weather Forecast Widget

Python 3.9+ local transaction-to-weather webhook integration. It reconciles incoming transaction events with the supplied SQLite test database, requests a local forecast, and posts a structured notification to the local receiver. Only successful, matching transactions send notifications.

## Local setup
See `README_SETUP.md`. The middleware uses environment variables `WEATHER_API_KEY`, `WEATHER_API_URL`, `NOTIFICATION_URL`, and `EVENT_KEY`. `.env.example` contains names and local URLs only; it is not a credential file.

## Test results
17/17 named acceptance scenarios passed, plus fixtures EV005-EV008. Results and genuine local receiver receipts are included. The Postman collection includes assertions, but testing was executed with an HTTP client harness. See `Technical_Implementation_Summary.pdf` for architecture, payload schema, and error handling.

All transaction and forecast data in this repository are local test fixtures.
