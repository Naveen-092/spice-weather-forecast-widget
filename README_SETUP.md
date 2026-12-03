# Local setup
Use Python 3.9 or later. Open two terminals in INPUT_FILES/starter. No pip install needed.
In BOTH terminals set WEATHER_API_KEY to the same locally chosen test string and EVENT_KEY to another locally chosen string. Set WEATHER_API_URL=http://127.0.0.1:8765/weather and NOTIFICATION_URL=http://127.0.0.1:8765/notifications.
Linux/macOS: export NAME=value. PowerShell: $env:NAME="value". Replace NAME and value for each setting above. Do not commit secrets; an optional .env file must be loaded into the environment manually.
Terminal 1: python services.py
Terminal 2: python integration.py
Check GET http://127.0.0.1:8765/health and http://127.0.0.1:8766/health. The unfinished POST /events returns 501 until implemented.
Import the Postman collection and set event_key and weather_key to your local values. Run cases in order, following ACCEPTANCE_SCENARIOS.md. Reset receiver and remove your own delivery-state database only before a fresh suite, with middleware stopped. Never delete the reference SQLite database. Keep receiver running for restart tests.
