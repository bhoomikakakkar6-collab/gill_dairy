"""Gill Dairy & Sweets: Flask + Firebase Firestore (port 5004)"""
import os, sys, json, time, secrets
from datetime import datetime, timedelta, timezone
from functools import wraps
from flask import Flask, request, jsonify
from flask_cors import CORS
from itsdangerous import URLSafeTimedSerializer, BadData
from werkzeug.security import generate_password_hash, check_password_hash
import firebase_admin
from firebase_admin import credentials, firestore
KEY = os.environ.get("FIREBASE_KEY") or "/etc/secrets/firebase-key.json"
firebase_admin.initialize_app(credentials.Certificate(KEY))
db = firestore.client()

app = Flask(__name__, static_folder=None)
CORS(app)
signer = URLSafeTimedSerializer(os.environ.get("SECRET_KEY") or secrets.token_hex(32))
IST = timezone(timedelta(hours=5, minutes=30))

# ── Helpers ──
def now():
    return datetime.now(timezone.utc)

def new_id():
    return time.time_ns() // 1000          # numeric, as the pages expect

def doc(col, key):
    return db.collection(col).document(str(key))

def plain(d):
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in d.items()}

def all_docs(col):
    rows = [s.to_dict() for s in db.collection(col).stream()]
    return sorted(rows, key=lambda r: r.get('created_at') or now(), reverse=True)

def body():
    return request.get_json(silent=True) or {}

def fail(message, code=400):
    return jsonify({"error": message}), code

def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            user = signer.loads(request.headers.get("Authorization", "").removeprefix("Bearer "), max_age=8 * 3600)
        except BadData:
            return fail("Please log in.", 401)
        if user.get("role") != "admin":
            return fail("Admins only.", 403)
        return fn(*args, **kwargs)
    return wrapper

def change(col, key, fields):
    ref = doc(col, key)
    if not ref.get().exists:
        return fail("Not found.", 404)
    ref.update(fields)
    return jsonify({"message": "Updated."})

def remove(col, key):
    ref = doc(col, key)
    if not ref.get().exists:
        return fail("Not found.", 404)
    ref.delete()
    return jsonify({"message": "Deleted."})

@app.route('/')
@app.route('/<path:name>')
def site_home(name='index.html'):
    from flask import send_from_directory
    if not name.lower().endswith(('.html', '.jpg', '.jpeg', '.png', '.webp', '.avif')):
        return fail("Not found.", 404)
    return send_from_directory(app.root_path, name)
    
@app.route('/health')
def health():
    return jsonify({"status": "ok"})

# ── Accounts ──
def save_account(email, password, name, role):
    doc('accounts', email).set({"email": email, "password": generate_password_hash(password),
                                "name": name, "role": role, "created_at": now()})

@app.route('/create-user', methods=['POST'])
def create_user():
    d = body()
    email = str(d.get('email') or '').strip().lower()
    password = str(d.get('password') or '')
    if '@' not in email or '/' in email:
        return fail("Invalid email.")
    if len(password) < 8 or not any(c.isdigit() for c in password) or not any(c.islower() for c in password):
        return fail("Password needs 8+ characters, a number and a lowercase letter.")
    if doc('accounts', email).get().exists:
        return fail("This email is already registered.", 409)
    save_account(email, password, str(d.get('name') or '').strip(), 'customer')
    return jsonify({"message": "User registered successfully!"}), 201

@app.route('/login', methods=['POST'])
def login():
    d = body()
    email = str(d.get('email') or '').strip().lower()
    if not email or '/' in email:
        return fail("Invalid email or password.", 401)
    user = doc('accounts', email).get().to_dict()
    if not user or not check_password_hash(user['password'], str(d.get('password') or '')):
        return fail("Invalid email or password.", 401)
    db.collection('logins').add({"email": email, "login_time": now(), "ip": request.remote_addr})
    return jsonify({"message": "Login successful!", "email": email, "role": user['role'],
                    "name": user.get('name') or email.split('@')[0],
                    "token": signer.dumps({"email": email, "role": user['role']})})

def history():
    out = {}
    for s in db.collection('logins').stream():
        r = s.to_dict()
        h = out.setdefault(r['email'], {"email": r['email'], "total_logins": 0, "last_login": r['login_time']})
        h['total_logins'] += 1
        h['last_login'] = max(h['last_login'], r['login_time'])
    return sorted(out.values(), key=lambda h: h['total_logins'], reverse=True)

@app.route('/login_history')
@require_admin
def login_history():
    return jsonify([plain(h) for h in history()])

@app.route('/users')
@require_admin
def get_users():
    seen = {h['email']: h for h in history()}
    return jsonify([plain({"id": u['email'], "email": u['email'], "name": u.get('name'),
                           "created_at": u.get('created_at'), **seen.get(u['email'], {})})
                    for u in all_docs('accounts')])

@app.route('/delete_user', methods=['DELETE'])
@require_admin
def delete_user():
    email = str(body().get('email') or '').strip().lower()
    if not email or '/' in email:
        return fail("Email is required.")
    for s in db.collection('logins').stream():
        if s.to_dict().get('email') == email:
            s.reference.delete()
    return remove('accounts', email)

@app.route('/stats')
@require_admin
def stats():
    h = history()
    today = now().astimezone(IST).date()
    return jsonify({"total_users": len(all_docs('accounts')),
                    "total_logins": sum(x['total_logins'] for x in h),
                    "active_today": sum(x['last_login'].astimezone(IST).date() == today for x in h),
                    "top_login_count": h[0]['total_logins'] if h else 0})

# ── Products ──
FIELDS = {'name': str, 'category': str, 'price': float, 'stock': int, 'unit': str,
          'description': str, 'image_url': str, 'status': str}

def product_fields(data):
    return {k: cast(data[k]) for k, cast in FIELDS.items() if k in data}

def save_product(fields):
    pid = new_id()
    doc('products', pid).set({"category": "", "stock": 0, "unit": "per piece", "description": "",
                              "image_url": "", "status": "active", **fields, "id": pid, "created_at": now()})
    return pid

@app.route('/products')
def get_products():
    cat = request.args.get('category')
    return jsonify([plain(p) for p in all_docs('products') if not cat or p.get('category') == cat])

@app.route('/products', methods=['POST'])
@require_admin
def add_product():
    try:
        f = product_fields(body())
        assert f['name'].strip() and f['price'] > 0
    except Exception:
        return fail("Name and a valid price are required.")
    return jsonify({"message": "Product added.", "id": save_product(f)}), 201

@app.route('/products/<int:pid>', methods=['PUT'])
@app.route('/products/<int:pid>/status', methods=['PATCH'])
@require_admin
def update_product(pid):
    try:
        f = product_fields(body())
    except (TypeError, ValueError):
        return fail("Invalid value.")
    return change('products', pid, f) if f else fail("No valid fields provided.")

@app.route('/products/<int:pid>', methods=['DELETE'])
@require_admin
def delete_product(pid):
    return remove('products', pid)

# ── Orders ──
@app.route('/orders', methods=['POST'])
def place_order():
    d = body()
    customer, phone, address = (str(d.get(k) or '').strip() for k in ('customer', 'phone', 'address'))
    if not (customer and phone and address):
        return fail("Name, phone and address are required.")
    try:
        cart = [(int(i['id']), int(i['qty'])) for i in d['items']]
        assert cart and all(0 < q <= 100 for _, q in cart)
    except Exception:
        return fail("Invalid cart.")
    amount, lines = 0, []
    for pid, qty in cart:
        item = doc('products', pid).get().to_dict()
        if not item or item['status'] != 'active' or item['stock'] < qty:
            return fail("An item is unavailable. Please refresh.", 409)
        amount += item['price'] * qty
        lines.append(f"{item['name']} x{qty}")
    oid, ref = new_id(), '#GDS-' + secrets.token_hex(4).upper()
    doc('orders', oid).set({"id": oid, "order_ref": ref, "customer": customer, "phone": phone,
        "address": address, "email": str(d.get('email') or ''), "items": ', '.join(lines),
        "amount": amount, "delivery_fee": 30, "discount": 0,
        "payment": str(d.get('payment') or 'Cash on Delivery'), "status": "pending",
        "rider_id": None, "created_at": now()})
    return jsonify({"message": "Order placed.", "id": oid, "order_ref": ref}), 201

@app.route('/orders')
@require_admin
def get_orders():
    status = request.args.get('status')
    names = {r['id']: r['name'] for r in all_docs('riders')}
    return jsonify([plain({**o, "rider_name": names.get(o.get('rider_id'))})
                    for o in all_docs('orders') if not status or o['status'] == status])

@app.route('/orders/<int:oid>/status', methods=['PATCH'])
@require_admin
def update_order_status(oid):
    status = body().get('status')
    if status not in ('pending', 'preparing', 'out_for_delivery', 'delivered', 'cancelled'):
        return fail("Invalid status.")
    return change('orders', oid, {"status": status})

@app.route('/orders/<int:oid>', methods=['DELETE'])
@require_admin
def cancel_order(oid):
    return change('orders', oid, {"status": "cancelled"})

# ── Riders ──
@app.route('/riders')
@require_admin
def get_riders():
    return jsonify([plain(r) for r in all_docs('riders')])

@app.route('/riders', methods=['POST'])
@require_admin
def add_rider():
    d = body()
    name = str(d.get('name') or '').strip()
    if not name:
        return fail("Name is required.")
    rid = new_id()
    doc('riders', rid).set({"id": rid, "name": name, "phone": d.get('phone'), "vehicle": d.get('vehicle'),
                            "vehicle_no": d.get('vehicle_no'), "status": "active", "rating": 5.0, "created_at": now()})
    return jsonify({"message": "Rider added.", "id": rid}), 201

@app.route('/riders/<int:rid>', methods=['DELETE'])
@require_admin
def delete_rider(rid):
    return remove('riders', rid)

# ── Revenue ──
@app.route('/revenue')
@require_admin
def revenue():
    today = now().astimezone(IST).date()
    res = dict.fromkeys(('total_all_time', 'this_month', 'this_week', 'today', 'delivered_count', 'pending_count'), 0)
    week = {}
    for o in reversed(all_docs('orders')):
        if o['status'] == 'cancelled':
            continue
        total = o['amount'] + o['delivery_fee'] - o['discount']
        day = o['created_at'].astimezone(IST).date()
        res['total_all_time'] += total
        res['this_month'] += total if (day.year, day.month) == (today.year, today.month) else 0
        res['this_week'] += total if day >= today - timedelta(days=today.weekday()) else 0
        res['today'] += total if day == today else 0
        res['delivered_count'] += o['status'] == 'delivered'
        res['pending_count'] += o['status'] == 'pending'
        if day > today - timedelta(days=7):
            week[day] = week.get(day, 0) + total
    res['weekly'] = [{"day": d.strftime('%a'), "amount": v} for d, v in sorted(week.items())]
    return jsonify(res)

# ── Setup commands ──
def seed():
    with open(os.path.join(app.root_path, 'seed.json'), encoding='utf-8') as f:
        rows = json.load(f)
    have = {p['name'] for p in all_docs('products')}
    for name, cat, price, desc, unit, stock in rows:
        if name not in have:
            save_product({"name": name, "category": cat, "price": float(price),
                          "description": desc, "unit": unit, "stock": int(stock)})

if __name__ == '__main__':
    if sys.argv[1:2] == ['make-admin']:
        save_account(sys.argv[2].lower(), sys.argv[3], 'Admin', 'admin'); sys.exit("Admin saved.")
    if sys.argv[1:] == ['seed']:
        seed(); sys.exit("Products added.")
    print("Open http://localhost:5004")
    app.run(port=5004)
