import os
import re
import csv
import io
import json
import time
import hmac
import secrets
import logging
from datetime import timedelta
from functools import wraps
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
from flask import Flask, render_template, request, redirect, url_for, session, abort, g, render_template_string, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_mail import Mail
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
import markupsafe
from sqlalchemy import UniqueConstraint
from google import genai

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("sansale247")

IS_PROD = bool(os.environ.get('RENDER')) or os.environ.get('APP_ENV') == 'production'

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

_secret = os.environ.get('SECRET_KEY')
if not _secret:
    if IS_PROD:
        raise RuntimeError("Thieu SECRET_KEY tren Render.")
    _secret = secrets.token_hex(32)
app.secret_key = _secret

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=IS_PROD,
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    MAX_CONTENT_LENGTH=25 * 1024 * 1024,
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
)

db_url = os.environ.get('DATABASE_URL')
if db_url:
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)
    app.config['SQLALCHEMY_DATABASE_URI'] = db_url
else:
    basedir = os.path.abspath(os.path.dirname(__file__))
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(basedir, 'sansale247.db')

app.config['MAIL_SERVER'] = 'smtp.gmail.com'
app.config['MAIL_PORT'] = 587
app.config['MAIL_USE_TLS'] = True
app.config['MAIL_USERNAME'] = os.environ.get('MAIL_USERNAME')
app.config['MAIL_PASSWORD'] = os.environ.get('MAIL_PASSWORD')
app.config['MAIL_DEFAULT_SENDER'] = app.config['MAIL_USERNAME']
mail = Mail(app)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
AI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

_AI_SEARCH_CACHE = {}
_AI_CACHE_TTL = 180

UPLOAD_FOLDER = os.path.join(app.root_path, 'static', 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
ALLOWED_EXT = {'png', 'jpg', 'jpeg', 'gif', 'webp'}

db = SQLAlchemy(app)

DEFAULT_AVATAR = "https://cdn-icons-png.flaticon.com/512/847/847969.png"
DEFAULT_DEAL_IMAGE = "https://cdn-icons-png.flaticon.com/512/3523/3523063.png"
BRAND_AUTHOR = "San Sale 247"
USERNAME_RE = re.compile(r'^[A-Za-z0-9_.]{3,30}$')

CATEGORIES = [
    "Tất cả",
    "Công nghệ & Điện tử",
    "Thời trang & Mỹ phẩm",
    "Gia dụng",
    "Mã giảm giá & Voucher",
]

AFF_SUB_ID = os.environ.get('AFF_SUB_ID', 'sansale247')


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=True)
    password = db.Column(db.String(200), nullable=True)
    full_name = db.Column(db.String(100), nullable=True)
    avatar = db.Column(db.String(500), default=DEFAULT_AVATAR)
    role = db.Column(db.String(20), default="user")


class Food(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    category = db.Column(db.String(100), default="Công nghệ & Điện tử")
    time = db.Column(db.String(50), default="Hôm nay")
    servings = db.Column(db.String(50), default="Shopee / Lazada")
    difficulty = db.Column(db.String(50), default="Hot Deal")
    image = db.Column(db.String(500), nullable=False)
    aff_link = db.Column(db.String(1000), default="https://shopee.vn")
    price = db.Column(db.String(50), default="Liên hệ")
    old_price = db.Column(db.String(50), default="")
    discount = db.Column(db.String(20), default="")
    sold = db.Column(db.String(50), default="Deal Hot")
    ingredients = db.Column(db.Text, nullable=False, default="")
    status = db.Column(db.String(20), default="approved")
    author_name = db.Column(db.String(100), default=BRAND_AUTHOR)
    author_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    clicks = db.Column(db.Integer, default=0)


class RecipeStep(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    food_id = db.Column(db.Integer, db.ForeignKey('food.id'), nullable=False)
    step_number = db.Column(db.Integer, nullable=False)
    description = db.Column(db.Text, nullable=False)
    image_url = db.Column(db.String(500), nullable=True)


class Like(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    food_id = db.Column(db.Integer, db.ForeignKey('food.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)


class Favorite(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    food_id = db.Column(db.Integer, db.ForeignKey('food.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    __table_args__ = (UniqueConstraint('user_id', 'food_id', name='uq_favorite_user_food'),)


class Comment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    food_id = db.Column(db.Integer, db.ForeignKey('food.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    user_name = db.Column(db.String(100), nullable=False)
    user_avatar = db.Column(db.String(500), nullable=False)
    content = db.Column(db.Text, nullable=False)
    rating = db.Column(db.Integer, nullable=True)


@app.template_filter('nl2br')
def nl2br_filter(s):
    if not s:
        return ""
    return markupsafe.Markup(str(markupsafe.escape(s)).replace('\n', '<br>\n'))


def csrf_token():
    if '_csrf' not in session:
        session['_csrf'] = secrets.token_hex(32)
    return session['_csrf']


app.jinja_env.globals['csrf_token'] = csrf_token


@app.before_request
def csrf_protect():
    if request.path in ('/api/ai-search', '/api/ai-chat'):
        return
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        exp = session.get('_csrf')
        sent = request.form.get('csrf_token') or request.headers.get('X-CSRFToken')
        if not exp or not sent or not hmac.compare_digest(exp, sent):
            abort(400)


@app.after_request
def security_headers(resp):
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    return resp


def get_current_user():
    if 'current_user' not in g:
        uid = session.get('user_id')
        g.current_user = User.query.get(uid) if uid else None
    return g.current_user


@app.before_request
def load_user():
    if session.get('user_id'):
        u = get_current_user()
        if not u:
            session.clear()


@app.context_processor
def inject_user():
    return {'current_user': get_current_user()}


def login_required(view):
    @wraps(view)
    def wrapped(*a, **k):
        if not get_current_user():
            return redirect(url_for('login'))
        return view(*a, **k)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*a, **k):
        u = get_current_user()
        if not u or u.role != 'admin':
            return redirect(url_for('login') + '?next=' + request.path)
        return view(*a, **k)
    return wrapped


def normalize_category(cat_str):
    c = re.sub(r'\s+', ' ', str(cat_str or '').strip())
    if not c:
        return "Công nghệ & Điện tử"
    low = c.lower()
    if low in ("tất cả", "all"):
        return "Tất cả"
    if any(k in low for k in ("công nghệ", "điện tử", "tai nghe", "sạc", "điện thoại", "laptop")):
        return "Công nghệ & Điện tử"
    if any(k in low for k in ("thời trang", "mỹ phẩm", "làm đẹp", "áo", "váy", "giày")):
        return "Thời trang & Mỹ phẩm"
    if any(k in low for k in ("gia dụng", "nhà cửa", "bếp", "nồi", "đời sống")):
        return "Gia dụng"
    if any(k in low for k in ("mã", "voucher", "giảm giá", "coupon")):
        return "Mã giảm giá & Voucher"
    return c if c in CATEGORIES else "Công nghệ & Điện tử"


def parse_price_vnd(price_str):
    if not price_str:
        return None
    s = str(price_str).lower().strip()
    m_k = re.search(r'(\d+(?:[.,]\d+)?)\s*k\b', s)
    if m_k:
        return int(float(m_k.group(1).replace(',', '.')) * 1000)
    digits = re.sub(r'[^\d]', '', s)
    return int(digits) if digits else None


def build_aff_url(raw_url, sub_id=None):
    url = (raw_url or "").strip()
    if not url:
        return "https://shopee.vn"
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    if not any(domain in host for domain in ("shopee", "lazada", "s.shopee.vn", "involvey", "goeco", "atplink", "shorten")):
        return url
    query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    tag = (sub_id or AFF_SUB_ID or "sansale247").strip()
    if tag and "sub_id1" not in query_params and "utm_source" not in query_params:
        query_params["sub_id1"] = tag
        query_params["utm_source"] = tag
    new_query = urlencode(query_params)
    return urlunparse(parsed._replace(query=new_query))


def extract_voucher_code(deal):
    text = f"{deal.ingredients or ''} {deal.difficulty or ''}"
    m = re.search(r'(?:mã|code|voucher)\s*[:\-]?\s*([A-Z0-9_-]{4,24})', text, flags=re.IGNORECASE)
    return m.group(1).upper() if m else ""


def build_social_caption(deal, aff_url):
    code = extract_voucher_code(deal)
    lines = [
        f"🔥 {deal.name}",
        f"💰 Giá săn sale: {deal.price}" + (f" (Giá gốc: {deal.old_price})" if deal.old_price else ""),
    ]
    if deal.discount:
        lines.append(f"📉 Giảm sâu: {deal.discount}")
    if code:
        lines.append(f"🎟️ Nhập mã: {code}")
    lines.append(f"🛒 Link chốt deal: {aff_url}")
    return "\n".join(lines)


def serialize_deal(r):
    plat = "lazada" if "lazada" in (r.aff_link or "").lower() or "lazada" in (r.servings or "").lower() else "shopee"
    aff_url = build_aff_url(r.aff_link, sub_id=f"{AFF_SUB_ID}_deal{r.id}")
    return {
        "id": r.id,
        "title": r.name,
        "category": r.category,
        "sale_price": r.price,
        "price_num": parse_price_vnd(r.price),
        "original_price": r.old_price,
        "discount": (r.discount or "").replace("-", "").replace("%", "").strip(),
        "sold_text": r.sold,
        "platform": plat,
        "image_url": r.image or DEFAULT_DEAL_IMAGE,
        "voucher_code": extract_voucher_code(r),
        "aff_url": aff_url,
        "social_caption": build_social_caption(r, aff_url),
        "is_hot": bool((r.clicks or 0) >= 5 or "hot" in (r.difficulty or "").lower()),
        "clicks": r.clicks or 0,
    }


def _extract_json_object(text):
    cleaned = re.sub(r'^```(?:json)?\s*|\s*```$', '', (text or "").strip(), flags=re.MULTILINE).strip()
    try:
        return json.loads(cleaned)
    except Exception:
        m = re.search(r'\{[\s\S]*\}', cleaned)
        if m:
            return json.loads(m.group(0))
        raise


def ai_smart_filter_deals(user_query, all_deals):
    if not ai_client or not user_query or not all_deals:
        return None, ""

    cache_key = f"{user_query.lower().strip()}|{[d.id for d in all_deals[:60]]}"
    now = time.time()
    cached = _AI_SEARCH_CACHE.get(cache_key)
    if cached and (now - cached["ts"]) < _AI_CACHE_TTL:
        return cached["ids"], cached["reason"]

    catalog = [
        {
            "id": d.id,
            "name": d.name,
            "category": d.category,
            "price": d.price,
            "price_vnd": parse_price_vnd(d.price),
            "discount": d.discount,
            "platform": d.servings,
            "note": (d.ingredients or "")[:120],
        }
        for d in all_deals[:80]
    ]

    prompt = f"""Bạn là công cụ tìm kiếm thông minh cho trang Săn Sale 247.
Truy vấn của người dùng: "{user_query}"

Danh sách deal (JSON):
{json.dumps(catalog, ensure_ascii=False)}

Trả về JSON hợp lệ theo mẫu:
{{"ids": [1, 2], "reason": "1 câu ngắn gọn giải thích bằng tiếng Việt"}}"""

    try:
        resp = ai_client.models.generate_content(
            model=AI_MODEL,
            contents=prompt,
        )
        data = _extract_json_object(resp.text)
        raw_ids = data.get("ids") if isinstance(data, dict) else []
        ids = []
        for i in (raw_ids or []):
            if isinstance(i, int):
                ids.append(i)
            elif isinstance(i, str) and i.isdigit():
                ids.append(int(i))
        reason = str(data.get("reason", "")).strip() if isinstance(data, dict) else ""
        _AI_SEARCH_CACHE[cache_key] = {"ids": ids, "reason": reason, "ts": now}
        return ids, reason
    except Exception as e:
        log.warning("AI search error: %s", e)
        return None, ""


@app.route("/go/<int:deal_id>")
def go_deal(deal_id):
    deal = Food.query.get_or_404(deal_id)
    deal.clicks = (deal.clicks or 0) + 1
    db.session.commit()
    target_url = build_aff_url(deal.aff_link, sub_id=f"{AFF_SUB_ID}_deal{deal.id}")
    return redirect(target_url, code=302)


@app.route("/deal/<int:deal_id>")
def deal_detail(deal_id):
    deal = Food.query.get_or_404(deal_id)
    plat = "lazada" if "lazada" in (deal.aff_link or "").lower() or "lazada" in (deal.servings or "").lower() else "shopee"
    aff_url = build_aff_url(deal.aff_link, sub_id=f"{AFF_SUB_ID}_detail{deal.id}")
    code = extract_voucher_code(deal)
    caption = build_social_caption(deal, aff_url)
    related = (
        Food.query.filter(Food.status == "approved", Food.id != deal.id, Food.category == deal.category)
        .order_by(Food.clicks.desc(), Food.id.desc())
        .limit(6)
        .all()
    )
    return render_template_string("""
<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{{ deal.name }} - {{ deal.price }} | Săn Sale 247</title>
  <style>
    body{font-family:'Segoe UI',sans-serif;background:#f4f6f8;margin:0;padding:20px;color:#222}
    .box{max-width:780px;margin:0 auto;background:#fff;border-radius:14px;padding:22px;box-shadow:0 4px 16px rgba(0,0,0,0.06)}
    .top-row{display:flex;gap:20px;flex-wrap:wrap}
    .top-row img{width:240px;height:240px;object-fit:cover;border-radius:10px;background:#fafafa}
    .info{flex:1;min-width:240px}
    .price{font-size:24px;font-weight:900;color:#ee4d2d}
    .old{text-decoration:line-through;color:#888;margin-left:8px}
    .btn-buy{display:inline-block;margin-top:14px;background:linear-gradient(135deg,#ee4d2d,#ff6a00);color:#fff;text-decoration:none;padding:12px 22px;border-radius:10px;font-weight:800}
    .voucher{margin-top:10px;background:#fff7e6;border:1px dashed #ffa940;color:#d46b08;padding:8px 12px;border-radius:8px;font-weight:700}
    .rel-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px;margin-top:14px}
    .rel-card{border:1px solid #eee;border-radius:10px;padding:10px;text-decoration:none;color:#222;display:block}
    .rel-card img{width:100%;height:110px;object-fit:cover;border-radius:6px}
  </style>
</head>
<body>
  <div class="box">
    <p><a href="/">← Quay lại danh sách deal</a></p>
    <div class="top-row">
      <img src="{{ deal.image or default_img }}" alt="{{ deal.name }}">
      <div class="info">
        <small style="color:#666;">{{ deal.category }} • {{ plat|upper }}</small>
        <h1 style="font-size:20px;margin:6px 0 10px;">{{ deal.name }}</h1>
        <div><span class="price">{{ deal.price }}</span>{% if deal.old_price %}<span class="old">{{ deal.old_price }}</span>{% endif %}</div>
        {% if code %}<div class="voucher">Mã giảm giá: {{ code }}</div>{% endif %}
        {% if deal.ingredients %}<div style="margin-top:10px;font-size:13.5px;color:#444;">{{ deal.ingredients|nl2br }}</div>{% endif %}
        <a class="btn-buy" href="/go/{{ deal.id }}" target="_blank" rel="nofollow sponsored noopener">LẤY MÃ & MUA NGAY ({{ deal.clicks or 0 }} lượt click)</a>
      </div>
    </div>
    {% if related %}
    <hr style="margin:22px 0;border:none;border-top:1px solid #eee;">
    <h3>Deal tương tự</h3>
    <div class="rel-grid">
      {% for r in related %}
      <a class="rel-card" href="/deal/{{ r.id }}">
        <img src="{{ r.image or default_img }}" alt="{{ r.name }}">
        <div style="font-size:12.5px;font-weight:700;margin-top:6px;">{{ r.name[:45] }}</div>
        <div style="color:#ee4d2d;font-weight:800;font-size:13px;margin-top:4px;">{{ r.price }}</div>
      </a>
      {% endfor %}
    </div>
    {% endif %}
  </div>
</body>
</html>
""", deal=deal, plat=plat, aff_url=aff_url, code=code, caption=caption, related=related, default_img=DEFAULT_DEAL_IMAGE)


@app.route("/")
def index():
    q = (request.args.get("q") or "").strip()
    cat = (request.args.get("cat") or "").strip()
    platform = (request.args.get("platform") or "").strip().lower()
    deal_type = (request.args.get("type") or "").strip().lower()
    max_price = request.args.get("max_price", type=int)

    cat_map = {
        "dien-tu": "Công nghệ & Điện tử",
        "gia-dung": "Gia dụng",
        "thoi-trang": "Thời trang & Mỹ phẩm",
        "my-pham": "Thời trang & Mỹ phẩm",
    }
    active_cat = cat_map.get(cat, cat)

    base_query = Food.query.filter(Food.status == "approved")
    if active_cat and active_cat != "Tất cả":
        base_query = base_query.filter(Food.category == active_cat)
    if platform in ("shopee", "lazada"):
        base_query = base_query.filter(
            db.or_(Food.servings.ilike(f"%{platform}%"), Food.aff_link.ilike(f"%{platform}%"))
        )
    if deal_type == "voucher":
        base_query = base_query.filter(
            db.or_(
                Food.category == "Mã giảm giá & Voucher",
                Food.ingredients.ilike("%mã%"),
                Food.ingredients.ilike("%voucher%"),
                Food.difficulty.ilike("%mã%"),
            )
        )

    ai_reason = ""
    rows = []

    if q and ai_client and len(q.split()) >= 2:
        candidates = base_query.order_by(Food.clicks.desc(), Food.id.desc()).limit(80).all()
        matched_ids, ai_reason = ai_smart_filter_deals(q, candidates)
        if matched_ids:
            id_map = {d.id: d for d in candidates}
            rows = [id_map[i] for i in matched_ids if i in id_map]

    if not rows:
        query = base_query
        if q:
            like_q = f"%{q}%"
            query = query.filter(
                db.or_(
                    Food.name.ilike(like_q),
                    Food.ingredients.ilike(like_q),
                    Food.difficulty.ilike(like_q),
                )
            )
        rows = query.order_by(Food.clicks.desc(), Food.id.desc()).limit(60).all()

    deals = [serialize_deal(r) for r in rows]
    if max_price:
        deals = [d for d in deals if d["price_num"] is not None and d["price_num"] <= max_price]

    return render_template(
        "index.html",
        deals=deals,
        q=q,
        ai_reason=ai_reason,
        ai_enabled=bool(ai_client),
        active_cat=cat or active_cat,
        active_platform=platform,
        max_price=max_price,
        categories=CATEGORIES,
    )


@app.route("/api/ai-search", methods=["POST"])
def api_ai_search():
    data = request.get_json(silent=True) or {}
    q = (data.get("q") or "").strip()
    if not q:
        return jsonify({"ok": False, "error": "Vui lòng nhập nội dung cần tìm."}), 400
    if not ai_client:
        return jsonify({"ok": False, "error": "AI chưa được bật (thiếu GEMINI_API_KEY)."}), 503

    candidates = Food.query.filter(Food.status == "approved").order_by(Food.clicks.desc(), Food.id.desc()).limit(80).all()
    matched_ids, reason = ai_smart_filter_deals(q, candidates)
    id_map = {d.id: d for d in candidates}

    if matched_ids:
        deals = [serialize_deal(id_map[i]) for i in matched_ids if i in id_map]
        return jsonify({"ok": True, "reason": reason or f"Gợi ý theo nhu cầu: \"{q}\"", "deals": deals})

    like_q = f"%{q}%"
    fallback_rows = Food.query.filter(
        Food.status == "approved",
        db.or_(Food.name.ilike(like_q), Food.ingredients.ilike(like_q), Food.category.ilike(like_q))
    ).limit(20).all()
    return jsonify({
        "ok": True,
        "reason": reason or f"Hiển thị deal liên quan đến \"{q}\"",
        "deals": [serialize_deal(r) for r in fallback_rows],
    })


@app.route("/api/ai-chat", methods=["POST"])
def api_ai_chat():
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    history = data.get("history") or []
    if not message:
        return jsonify({"ok": False, "reply": "Bạn muốn tìm deal gì hôm nay?"})
    if not ai_client:
        return jsonify({"ok": False, "reply": "Trợ lý AI chưa được cấu hình GEMINI_API_KEY trên hệ thống."})

    top_deals = Food.query.filter(Food.status == "approved").order_by(Food.clicks.desc(), Food.id.desc()).limit(45).all()
    deal_lines = "\n".join([
        f"- [ID {d.id}] {d.name} | Giá: {d.price} (Gốc: {d.old_price}) | Sàn: {d.servings} | Danh mục: {d.category} | Link: /deal/{d.id} | Ghi chú: {(d.ingredients or '')[:80]}"
        for d in top_deals
    ])

    recent_turns = []
    for item in history[-6:]:
        role = "Khách" if item.get("role") == "user" else "AI"
        txt = str(item.get("text") or "").strip()[:220]
        if txt:
            recent_turns.append(f"{role}: {txt}")
    history_block = "\n".join(recent_turns)

    prompt = f"""Bạn là trợ lý mua sắm & săn sale thông minh của website Săn Sale 247.
Danh sách deal hiện có trên web:
{deal_lines}

Lịch sử trò chuyện gần đây:
{history_block if history_block else "(Chưa có)"}

Khách hỏi: "{message}"

Trả lời ngắn gọn, rõ ràng, thân thiện bằng tiếng Việt và kèm đường dẫn /deal/<ID> khi gợi ý sản phẩm."""

    try:
        resp = ai_client.models.generate_content(model=AI_MODEL, contents=prompt)
        return jsonify({"ok": True, "reply": (resp.text or "").strip()})
    except Exception as e:
        log.warning("AI chat error: %s", e)
        return jsonify({"ok": False, "reply": "Hệ thống AI đang bận, bạn thử gửi lại tin nhắn sau ít giây nhé!"})


@app.route("/api/ai-generate-desc", methods=["POST"])
@admin_required
def api_ai_generate_desc():
    if not ai_client:
        return jsonify({"ok": False, "error": "Chưa cấu hình GEMINI_API_KEY"}), 503
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    price = (data.get("price") or "").strip()
    old_price = (data.get("old_price") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "Nhập tên sản phẩm trước"}), 400

    prompt = f"""Viết mô tả ngắn gọn, thu hút để đăng deal săn sale cho sản phẩm:
Tên: {name}
Giá sale: {price}
Giá gốc: {old_price}

Chỉ trả về JSON hợp lệ (không markdown):
{{"category": "chọn 1 trong: Công nghệ & Điện tử, Thời trang & Mỹ phẩm, Gia dụng, Mã giảm giá & Voucher", "ingredients": "2-3 dòng điểm nổi bật + nhắc lấy mã giảm giá/freeship"}}"""
    try:
        resp = ai_client.models.generate_content(model=AI_MODEL, contents=prompt)
        parsed = _extract_json_object(resp.text)
        return jsonify({"ok": True, "data": parsed})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/ai-parse-shopee", methods=["POST"])
@admin_required
def api_ai_parse_shopee():
    data = request.get_json(silent=True) or {}
    raw_text = (data.get("raw_text") or "").strip()
    if not raw_text:
        return jsonify({"ok": False, "error": "Vui lòng dán link hoặc nội dung sản phẩm Shopee."}), 400

    urls = re.findall(r'https?://[^\s\)\]]+', raw_text)
    aff_link = ""
    image_link = ""
    for u in urls:
        low_u = u.lower()
        if any(ext in low_u for ext in (".jpg", ".jpeg", ".png", ".webp", "susercontent.com")):
            if not image_link:
                image_link = u
        elif any(dom in low_u for dom in ("shopee", "s.shopee.vn", "lazada", "involvey", "goeco", "atplink")):
            if not aff_link:
                aff_link = u

    if not ai_client:
        return jsonify({
            "ok": True,
            "data": {
                "name": raw_text.splitlines()[0][:180],
                "category": "Công nghệ & Điện tử",
                "price": "",
                "old_price": "",
                "discount": "",
                "servings": "Lazada" if "lazada" in aff_link.lower() else "Shopee",
                "difficulty": "HOT DEAL",
                "image": image_link,
                "aff_link": aff_link,
                "ingredients": "Freeship đơn 0đ - Số lượng deal có hạn"
            }
        })

    prompt = f"""Trích xuất thông tin deal từ nội dung/link Shopee dưới đây để điền vào form đăng deal:
\"\"\"{raw_text[:2500]}\"\"\"

Chỉ trả về JSON hợp lệ (không markdown):
{{
  "name": "tên sản phẩm ngắn gọn, rõ ràng",
  "category": "chọn 1 trong: Công nghệ & Điện tử, Thời trang & Mỹ phẩm, Gia dụng, Mã giảm giá & Voucher",
  "price": "giá sale định dạng VD: 149.000đ",
  "old_price": "giá gốc định dạng VD: 269.000đ (nếu có)",
  "discount": "% giảm định dạng VD: 45% (nếu có)",
  "servings": "Shopee hoặc Lazada",
  "difficulty": "nhãn/mã ngắn VD: HOT DEAL",
  "image": "{image_link}",
  "aff_link": "{aff_link}",
  "ingredients": "2-3 dòng mô tả hấp dẫn + nhắc lấy voucher/freeship"
}}"""

    try:
        resp = ai_client.models.generate_content(model=AI_MODEL, contents=prompt)
        parsed = _extract_json_object(resp.text)
        if not isinstance(parsed, dict):
            parsed = {}
        parsed["category"] = normalize_category(parsed.get("category"))
        if aff_link and not parsed.get("aff_link"):
            parsed["aff_link"] = aff_link
        if image_link and not parsed.get("image"):
            parsed["image"] = image_link
        if not parsed.get("servings"):
            parsed["servings"] = "Lazada" if "lazada" in (parsed.get("aff_link") or "").lower() else "Shopee"
        return jsonify({"ok": True, "data": parsed})
    except Exception as e:
        log.warning("AI parse shopee error: %s", e)
        return jsonify({"ok": False, "error": f"Lỗi AI: {e}"}), 500


@app.route("/login", methods=["GET", "POST"])
def login():
    next_url = request.args.get("next") or url_for("index")
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        user = User.query.filter(
            db.or_(User.username == username, User.email == username)
        ).first()
        if user and user.password and check_password_hash(user.password, password):
            session.permanent = True
            session["user_id"] = user.id
            return redirect(next_url if next_url.startswith("/") else url_for("index"))
        return render_template_string("<h3>Sai tài khoản hoặc mật khẩu</h3><a href='/login'>Thử lại</a>"), 401
    return render_template_string("""
    <form method="post">
      <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
      <h2>Đăng nhập Săn Sale 247</h2>
      <input type="text" name="username" placeholder="Username hoặc Email" required>
      <input type="password" name="password" placeholder="Mật khẩu" required>
      <button type="submit">Đăng nhập</button>
    </form>
    """)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin():
    if request.method == "POST":
        action = request.form.get("action") or "create"
        if action == "delete":
            deal_id = request.form.get("deal_id", type=int)
            item = Food.query.get(deal_id)
            if item:
                db.session.delete(item)
                db.session.commit()
            return redirect(url_for("admin"))

        name = (request.form.get("name") or "").strip()
        if not name:
            return redirect(url_for("admin"))
        category = normalize_category(request.form.get("category"))
        price = (request.form.get("price") or "0đ").strip()
        old_price = (request.form.get("old_price") or "").strip()
        discount = (request.form.get("discount") or "").strip()
        sold = (request.form.get("sold") or "Deal Hot").strip()
        servings = (request.form.get("servings") or "Shopee").strip()
        difficulty = (request.form.get("difficulty") or "Hot Deal").strip()
        image = (request.form.get("image") or DEFAULT_DEAL_IMAGE).strip()
        aff_link = (request.form.get("aff_link") or "https://shopee.vn").strip()
        ingredients = (request.form.get("ingredients") or "").strip()

        new_deal = Food(
            name=name,
            category=category,
            price=price,
            old_price=old_price,
            discount=discount,
            sold=sold,
            servings=servings,
            difficulty=difficulty,
            image=image,
            aff_link=aff_link,
            ingredients=ingredients,
            status="approved",
            author_name=BRAND_AUTHOR,
            author_id=get_current_user().id if get_current_user() else None,
        )
        db.session.add(new_deal)
        db.session.commit()
        return redirect(url_for("admin"))

    all_deals = Food.query.order_by(Food.id.desc()).limit(100).all()
    enriched = []
    for d in all_deals:
        aff = build_aff_url(d.aff_link, sub_id=f"{AFF_SUB_ID}_deal{d.id}")
        enriched.append({
            "obj": d,
            "aff_url": aff,
            "caption": build_social_caption(d, aff),
        })

    return render_template_string("""
    <h2>Quản trị Deal - Săn Sale 247</h2>
    <p><a href="/">Về trang chủ</a> | <a href="/logout">Đăng xuất</a></p>

    <div style="background:#fff7ed;border:1px solid #fdba74;padding:12px;border-radius:8px;margin-bottom:16px;">
      <strong>⚡ Nhập nhanh từ Shopee (dán link hoặc copy text sản phẩm):</strong><br>
      <textarea id="quickShopeeInput" rows="3" cols="65" placeholder="Dán link Shopee/s.shopee.vn hoặc copy tên + giá + link từ trang Shopee Affiliate vào đây..."></textarea><br>
      <button type="button" onclick="parseShopeeQuick()" style="margin-top:6px;background:#ea580c;color:#fff;border:none;padding:6px 12px;border-radius:6px;cursor:pointer;">🚀 Tự điền form bằng AI</button>
      <span id="quickStatus" style="margin-left:8px;font-size:13px;color:#555;"></span>
    </div>

    <form method="post" id="dealForm">
      <input type="hidden" name="csrf_token" id="csrfToken" value="{{ csrf_token() }}">
      <input type="hidden" name="action" value="create">
      <input type="text" name="name" id="dealName" placeholder="Tên sản phẩm / deal" required>
      <button type="button" onclick="genAI()" style="background:#6366f1;color:#fff;border:none;padding:4px 10px;border-radius:6px;cursor:pointer;">✨ AI tự viết mô tả</button><br>
      <input type="text" name="category" id="dealCat" placeholder="Danh mục (VD: Công nghệ & Điện tử, Gia dụng...)" value="Công nghệ & Điện tử"><br>
      <input type="text" name="price" id="dealPrice" placeholder="Giá sale (VD: 149.000đ)" required><br>
      <input type="text" name="old_price" id="dealOldPrice" placeholder="Giá gốc (VD: 269.000đ)"><br>
      <input type="text" name="discount" id="dealDiscount" placeholder="% giảm (VD: 45%)"><br>
      <input type="text" name="servings" id="dealServings" placeholder="Sàn (Shopee / Lazada)" value="Shopee"><br>
      <input type="text" name="difficulty" id="dealDiff" placeholder="Nhãn / Mã (VD: HOT DEAL | Mã: SALE50K)"><br>
      <input type="text" name="image" id="dealImage" placeholder="Link ảnh sản phẩm"><br>
      <input type="text" name="aff_link" id="dealAff" placeholder="Link Affiliate Shopee / Lazada" required><br>
      <textarea name="ingredients" id="dealIng" rows="3" cols="50" placeholder="Ghi chú & mã giảm giá (VD: Mã: SALE50K, freeship đơn 0đ)"></textarea><br>
      <button type="submit">Đăng Deal</button>
    </form>
    <script>
      function fillFormData(d) {
        if (!d) return;
        if (d.name) document.getElementById('dealName').value = d.name;
        if (d.category) document.getElementById('dealCat').value = d.category;
        if (d.price) document.getElementById('dealPrice').value = d.price;
        if (d.old_price) document.getElementById('dealOldPrice').value = d.old_price;
        if (d.discount) document.getElementById('dealDiscount').value = d.discount;
        if (d.servings) document.getElementById('dealServings').value = d.servings;
        if (d.difficulty) document.getElementById('dealDiff').value = d.difficulty;
        if (d.image) document.getElementById('dealImage').value = d.image;
        if (d.aff_link) document.getElementById('dealAff').value = d.aff_link;
        if (d.ingredients) document.getElementById('dealIng').value = d.ingredients;
      }

      async function parseShopeeQuick() {
        const rawText = document.getElementById('quickShopeeInput').value.trim();
        const st = document.getElementById('quickStatus');
        if (!rawText) return alert('Vui lòng dán link hoặc nội dung sản phẩm Shopee trước!');
        st.textContent = 'Đang phân tích bằng AI...';
        try {
          const res = await fetch('/api/ai-parse-shopee', {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'X-CSRFToken': document.getElementById('csrfToken').value
            },
            body: JSON.stringify({ raw_text: rawText })
          });
          const j = await res.json();
          if (j.ok && j.data) {
            fillFormData(j.data);
            st.textContent = 'Đã điền xong! Kiểm tra lại rồi bấm Đăng Deal.';
          } else {
            st.textContent = j.error || 'Không tách được dữ liệu';
          }
        } catch (err) {
          st.textContent = 'Lỗi kết nối: ' + err;
        }
      }

      async function genAI() {
        const name = document.getElementById('dealName').value;
        if (!name) return alert('Nhập tên sản phẩm trước!');
        const res = await fetch('/api/ai-generate-desc', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': document.getElementById('csrfToken').value
          },
          body: JSON.stringify({
            name: name,
            price: document.getElementById('dealPrice').value,
            old_price: document.getElementById('dealOldPrice').value
          })
        });
        const j = await res.json();
        if (j.ok) {
          document.getElementById('dealCat').value = j.data.category || '';
          document.getElementById('dealIng').value = j.data.ingredients || '';
        } else {
          alert(j.error || 'Lỗi AI');
        }
      }

      (function() {
        if (location.hash && location.hash.startsWith('#quick=')) {
          try {
            const raw = decodeURIComponent(location.hash.slice(7));
            const obj = JSON.parse(raw);
            fillFormData(obj);
            document.getElementById('quickShopeeInput').value = obj.raw_text || '';
          } catch (e) {}
        }
      })();
    </script>
    <hr>
    <h3>Danh sách Deal ({{ enriched|length }})</h3>
    {% for row in enriched %}
      <div style="border:1px solid #ccc;padding:10px;margin:10px 0;">
        <strong>#{{ row.obj.id }} - {{ row.obj.name }}</strong> | Giá: {{ row.obj.price }} | Click: <b>{{ row.obj.clicks or 0 }}</b><br>
        <small>Link Aff: {{ row.aff_url }}</small><br>
        <textarea rows="5" cols="60" readonly>{{ row.caption }}</textarea><br>
        <form method="post" style="display:inline;">
          <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
          <input type="hidden" name="action" value="delete">
          <input type="hidden" name="deal_id" value="{{ row.obj.id }}">
          <button type="submit">Xóa</button>
        </form>
      </div>
    {% endfor %}
    """, enriched=enriched)


@app.route("/export.csv")
@admin_required
def export_csv():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["id", "name", "category", "price", "old_price", "discount", "clicks", "aff_link"])
    for d in Food.query.order_by(Food.id.desc()).all():
        writer.writerow([d.id, d.name, d.category, d.price, d.old_price, d.discount, d.clicks or 0, d.aff_link])
    output.seek(0)
    return app.response_class(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=sansale247_deals.csv"},
    )


with app.app_context():
    db.create_all()
    admin_user = os.environ.get("ADMIN_USERNAME", "admin")
    admin_pass = os.environ.get("ADMIN_PASSWORD")
    if admin_pass and not User.query.filter_by(username=admin_user).first():
        u = User(
            username=admin_user,
            password=generate_password_hash(admin_pass),
            full_name=BRAND_AUTHOR,
            role="admin",
        )
        db.session.add(u)
        db.session.commit()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=not IS_PROD)
