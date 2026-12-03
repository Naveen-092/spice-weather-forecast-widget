import hmac
import json
import logging
import os
import sqlite3
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
REFERENCE_DB = ROOT / 'transactions.sqlite'
STATE_DB = Path(os.environ.get('INTEGRATION_STATE_DB', str(Path(__file__).resolve().parent / 'integration_state.sqlite')))
WEATHER_API_KEY = os.environ.get('WEATHER_API_KEY', '')
WEATHER_API_URL = os.environ.get('WEATHER_API_URL', '').rstrip('/')
NOTIFICATION_URL = os.environ.get('NOTIFICATION_URL', '')
EVENT_KEY = os.environ.get('EVENT_KEY', '')
REQUEST_TIMEOUT = 0.75
MAX_BODY_BYTES = 64 * 1024
PROCESS_LOCK = threading.RLock()

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
LOGGER = logging.getLogger('weather-integration')


def init_state():
    STATE_DB.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(STATE_DB, timeout=5) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS delivered_events (
            event_id TEXT PRIMARY KEY,
            transaction_id TEXT NOT NULL,
            amount_minor INTEGER NOT NULL,
            currency TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            delivered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )''')


def json_response(handler, status, payload):
    body = json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    handler.send_response(status)
    handler.send_header('Content-Type', 'application/json; charset=utf-8')
    handler.send_header('Content-Length', str(len(body)))
    handler.end_headers()
    try:
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError):
        pass


def valid_event(event):
    if not isinstance(event, dict):
        return False
    required = ('event_id', 'transaction_id', 'status', 'amount_minor', 'currency')
    if any(key not in event for key in required):
        return False
    if not all(isinstance(event[key], str) and event[key].strip() for key in ('event_id', 'transaction_id')):
        return False
    if event['status'] not in ('success', 'pending', 'failed'):
        return False
    if isinstance(event['amount_minor'], bool) or not isinstance(event['amount_minor'], int) or event['amount_minor'] <= 0:
        return False
    return event['currency'] == 'INR'


def reconcile(event):
    uri = 'file:{}?mode=ro'.format(REFERENCE_DB.as_posix())
    with sqlite3.connect(uri, uri=True, timeout=1) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            'SELECT transaction_id, status, amount_minor, currency, city FROM transactions WHERE transaction_id = ?',
            (event['transaction_id'],),
        ).fetchone()
    if row is None:
        return None
    return dict(row)


def request_json(url, method='GET', payload=None, headers=None):
    encoded = None if payload is None else json.dumps(payload, separators=(',', ':')).encode('utf-8')
    request_headers = dict(headers or {})
    if encoded is not None:
        request_headers['Content-Type'] = 'application/json'
    req = Request(url, data=encoded, headers=request_headers, method=method)
    with urlopen(req, timeout=REQUEST_TIMEOUT) as response:
        raw = response.read(128 * 1024)
        return response.status, json.loads(raw.decode('utf-8'))


def retrying_json(url, method='GET', payload=None, headers=None):
    last_reason = 'temporary upstream failure'
    for attempt in range(2):
        try:
            status, result = request_json(url, method, payload, headers)
            return status, result, None
        except HTTPError as exc:
            # HTTPError is a response; retry only service-unavailable responses.
            if exc.code == 503 and attempt == 0:
                last_reason = 'upstream unavailable'
                continue
            return exc.code, None, 'permanent'
        except (URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError):
            last_reason = 'upstream timeout or invalid response'
            if attempt == 0:
                continue
            return None, None, last_reason
    return None, None, last_reason


def valid_forecast(forecast, city):
    if not isinstance(forecast, dict):
        return False
    if forecast.get('city') != city:
        return False
    if not isinstance(forecast.get('date'), str):
        return False
    try:
        date.fromisoformat(forecast['date'])
    except ValueError:
        return False
    temp = forecast.get('temperature_c')
    if isinstance(temp, bool) or not isinstance(temp, (int, float)):
        return False
    if not isinstance(forecast.get('condition'), str) or not forecast['condition'].strip():
        return False
    return True


def event_hash(event):
    stable = {key: event[key] for key in ('transaction_id', 'status', 'amount_minor', 'currency')}
    return __import__('hashlib').sha256(json.dumps(stable, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class Handler(BaseHTTPRequestHandler):
    server_version = 'WeatherIntegration/1.0'

    def log_message(self, fmt, *args):
        # Avoid access logs that may include request paths or other request data.
        return

    def do_GET(self):
        if self.path == '/health':
            return json_response(self, 200, {'status': 'ok'})
        return json_response(self, 404, {'error': 'not found'})

    def do_POST(self):
        if self.path != '/events':
            return json_response(self, 404, {'error': 'not found'})
        supplied_key = self.headers.get('X-Event-Key', '')
        if not EVENT_KEY or not hmac.compare_digest(supplied_key, EVENT_KEY):
            LOGGER.info('event_id=%s outcome=unauthorized', '-')
            return json_response(self, 401, {'error': 'unauthorized'})
        if self.headers.get_content_type() != 'application/json':
            LOGGER.info('event_id=%s outcome=invalid_content_type', '-')
            return json_response(self, 400, {'error': 'Content-Type must be application/json'})
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0 or length > MAX_BODY_BYTES:
                raise ValueError('invalid length')
            event = json.loads(self.rfile.read(length).decode('utf-8'))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            LOGGER.info('event_id=%s outcome=invalid_json', '-')
            return json_response(self, 400, {'error': 'invalid JSON'})
        event_id = event.get('event_id', '-') if isinstance(event, dict) else '-'
        if not valid_event(event):
            LOGGER.info('event_id=%s outcome=invalid_event', event_id)
            return json_response(self, 400, {'error': 'invalid event'})

        # Serialize event processing so simultaneous retries cannot both deliver.
        with PROCESS_LOCK:
            digest = event_hash(event)
            with sqlite3.connect(STATE_DB, timeout=5) as db:
                existing = db.execute(
                    'SELECT payload_hash FROM delivered_events WHERE event_id = ?', (event['event_id'],)
                ).fetchone()
            if existing:
                if not hmac.compare_digest(existing[0], digest):
                    LOGGER.info('event_id=%s outcome=conflict', event['event_id'])
                    return json_response(self, 409, {'error': 'event_id already used with different transaction data'})
                LOGGER.info('event_id=%s outcome=duplicate', event['event_id'])
                return json_response(self, 200, {'outcome': 'duplicate'})

            try:
                transaction = reconcile(event)
            except (sqlite3.Error, OSError):
                LOGGER.exception('event_id=%s outcome=database_error', event['event_id'])
                return json_response(self, 503, {'error': 'transaction lookup unavailable'})
            if transaction is None:
                LOGGER.info('event_id=%s outcome=not_found', event['event_id'])
                return json_response(self, 404, {'error': 'unknown transaction'})
            if any(event[k] != transaction[k] for k in ('transaction_id', 'status', 'amount_minor', 'currency')):
                LOGGER.info('event_id=%s outcome=reconciliation_mismatch', event['event_id'])
                return json_response(self, 409, {'error': 'transaction does not match reference record'})
            if event['status'] != 'success':
                LOGGER.info('event_id=%s outcome=ignored', event['event_id'])
                return json_response(self, 200, {'outcome': 'ignored'})

            weather_url = WEATHER_API_URL + '/' + quote(transaction['city'], safe='')
            wstatus, forecast, werror = retrying_json(
                weather_url, headers={'X-API-Key': WEATHER_API_KEY, 'Accept': 'application/json'}
            )
            if wstatus == 401:
                LOGGER.info('event_id=%s outcome=weather_unauthorized', event['event_id'])
                return json_response(self, 502, {'error': 'weather service authorization failed'})
            if wstatus == 503 or wstatus is None:
                LOGGER.info('event_id=%s outcome=weather_unavailable', event['event_id'])
                return json_response(self, 503, {'error': 'weather service unavailable'})
            if werror or not valid_forecast(forecast, transaction['city']):
                LOGGER.info('event_id=%s outcome=invalid_forecast', event['event_id'])
                return json_response(self, 502, {'error': 'weather service returned invalid forecast'})

            notification = {
                'event_id': event['event_id'],
                'transaction_id': transaction['transaction_id'],
                'amount_minor': transaction['amount_minor'],
                'currency': transaction['currency'],
                'city': transaction['city'],
                'forecast': forecast,
            }
            nstatus, nresponse, nerror = retrying_json(
                NOTIFICATION_URL, method='POST', payload=notification, headers={'Accept': 'application/json'}
            )
            if nstatus == 503 or nstatus is None:
                LOGGER.info('event_id=%s outcome=notification_unavailable', event['event_id'])
                return json_response(self, 503, {'error': 'notification service unavailable'})
            if nerror or nstatus not in (200, 201):
                LOGGER.info('event_id=%s outcome=notification_rejected', event['event_id'])
                return json_response(self, 502, {'error': 'notification service rejected delivery'})

            # Only persist after receiver confirmation. Unique PK and process lock protect duplicates.
            try:
                with sqlite3.connect(STATE_DB, timeout=5) as db:
                    db.execute(
                        'INSERT INTO delivered_events(event_id, transaction_id, amount_minor, currency, payload_hash) VALUES (?, ?, ?, ?, ?)',
                        (event['event_id'], transaction['transaction_id'], transaction['amount_minor'], transaction['currency'], digest),
                    )
            except sqlite3.IntegrityError:
                LOGGER.info('event_id=%s outcome=duplicate', event['event_id'])
                return json_response(self, 200, {'outcome': 'duplicate'})
            LOGGER.info('event_id=%s outcome=sent', event['event_id'])
            return json_response(self, 200, {'outcome': 'sent'})


if __name__ == '__main__':
    if not all((EVENT_KEY, WEATHER_API_KEY, WEATHER_API_URL, NOTIFICATION_URL)):
        raise SystemExit('Set EVENT_KEY, WEATHER_API_KEY, WEATHER_API_URL and NOTIFICATION_URL')
    if not REFERENCE_DB.exists():
        raise SystemExit('Reference database not found: {}'.format(REFERENCE_DB))
    init_state()
    ThreadingHTTPServer(('127.0.0.1', 8766), Handler).serve_forever()
