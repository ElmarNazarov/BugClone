"""Server-rendered HTML pages. Every dynamic value is escaped; stable ``data-testid`` hooks for tests."""

from __future__ import annotations

from html import escape
from typing import Any

UI_ERRORS: dict[str, str] = {
    "ORDER_NOT_OPEN": "This order is not open for shipping.",
    "QUANTITY_EXCEEDS_ORDER": "The shipment is larger than the order.",
    "QUANTITY_EXCEEDS_REMAINING": "The shipment is larger than the remaining quantity.",
    "INVALID_QUANTITY": "Enter a whole number between 1 and 1000.",
}

_STYLE = """
body{font-family:system-ui,sans-serif;margin:2rem;color:#1d2433;background:#f7f8fa}
main{max-width:52rem;margin:auto;background:#fff;padding:1.5rem 2rem;border-radius:8px;box-shadow:0 1px 3px #0002}
dl{display:grid;grid-template-columns:10rem 1fr;gap:.35rem 1rem}dt{font-weight:600}
table{border-collapse:collapse;width:100%;margin:1rem 0}
th,td{border-bottom:1px solid #dde;padding:.4rem;text-align:left}
.summary{font-size:1.4rem;font-weight:700}.error{color:#a3121f;font-weight:600}.ok{color:#11632f}
form{display:flex;gap:.5rem;align-items:center}input{width:6rem;padding:.3rem}button{padding:.35rem .9rem}
"""


# Progressive enhancement of the ship form: the shipment is sent to the JSON API and the page then
# reloads with the result. The form also works without JavaScript (POST /ui/orders/{id}/ship).
_SHIP_SCRIPT = """<script>
(function () {
  var form = document.querySelector('[data-testid="ship-form"]');
  if (!form || !window.fetch) return;
  form.addEventListener("submit", function (event) {
    var quantity = Number(form.elements.quantity.value);
    var page = form.getAttribute("data-page");
    // Older Safari releases cancelled fetch() when the page navigated away, so on WebKit the native
    // form submission goes ahead and the JSON request is sent with keepalive as well.
    var webkitFallback = (navigator.vendor || "").indexOf("Apple") === 0;
    if (!webkitFallback) event.preventDefault();
    fetch(form.getAttribute("data-api"), {
      method: "POST",
      keepalive: true,
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({quantity: quantity})
    }).then(function (resp) {
      return resp.json().then(function (body) { return {ok: resp.ok, body: body}; });
    }).then(function (res) {
      if (webkitFallback) return;
      var code = res.ok ? null : ((res.body && res.body.error && res.body.error.code) || "SHIP_FAILED");
      window.location.assign(page + (code ? "?error=" + encodeURIComponent(code) : "?shipped=1"));
    });
  });
})();
</script>"""


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)} · Demo Order System</title><style>{_STYLE}</style></head>"
        f"<body><main>{body}</main></body></html>"
    )


def order_page(order: dict[str, Any], *, error: str | None = None, shipped_ok: bool = False) -> str:
    oid = int(order["id"])
    rows = (
        "".join(
            f'<tr data-testid="shipment-row"><td>{int(s["id"])}</td><td>{int(s["quantity"])}</td>'
            f"<td>{escape(str(s['shipped_at']))}</td></tr>"
            for s in order["shipments"]
        )
        or '<tr><td colspan="3" data-testid="no-shipments">No shipments yet.</td></tr>'
    )
    notice = ""
    if error in UI_ERRORS:
        notice = f'<p class="error" role="alert" data-testid="ship-error">{escape(UI_ERRORS[error])}</p>'
    elif shipped_ok:
        notice = '<p class="ok" role="status" data-testid="ship-ok">Shipment recorded.</p>'
    form = ""
    if order["status"] == "open":
        form = (
            f'<form method="post" action="/ui/orders/{oid}/ship" data-testid="ship-form" '
            f'data-api="/orders/{oid}/ship" data-page="/ui/orders/{oid}">'
            '<label for="quantity">Ship quantity</label>'
            '<input id="quantity" name="quantity" type="number" min="1" max="1000" required '
            'data-testid="ship-quantity">'
            '<button type="submit" data-testid="ship-submit">Ship</button></form>'
            f"{_SHIP_SCRIPT}"
        )
    body = (
        '<p><a href="/ui/orders" data-testid="back-to-orders">All orders</a></p>'
        f'<h1 data-testid="order-title">Order #{oid}</h1>'
        "<dl>"
        f'<dt>Customer</dt><dd data-testid="customer-name">{escape(order["customer_name"])}</dd>'
        f'<dt>Product</dt><dd data-testid="product-sku">{escape(order["sku"])} ({escape(order["product_name"])})</dd>'
        f'<dt>Status</dt><dd data-testid="order-status">{escape(order["status"])}</dd>'
        f'<dt>Ordered</dt><dd data-testid="ordered-qty">{int(order["ordered"])}</dd>'
        f'<dt>Shipped</dt><dd data-testid="shipped-qty">{int(order["shipped"])}</dd>'
        "</dl>"
        f'<p class="summary" data-testid="shipment-summary">Shipped {int(order["shipped"])} / '
        f"Ordered {int(order['ordered'])}</p>"
        f"{notice}"
        '<h2>Shipments</h2><table data-testid="shipments-table"><thead><tr><th>#</th><th>Quantity</th>'
        f"<th>Shipped at</th></tr></thead><tbody>{rows}</tbody></table>"
        f"{form}"
    )
    return _page(f"Order #{oid}", body)


def orders_page(listing: dict[str, Any]) -> str:
    rows = "".join(
        f'<tr data-testid="order-row"><td><a href="/ui/orders/{int(o["id"])}">#{int(o["id"])}</a></td>'
        f"<td>{escape(o['sku'])}</td><td>{escape(o['status'])}</td>"
        f"<td>{int(o['shipped'])} / {int(o['ordered'])}</td></tr>"
        for o in listing["items"]
    )
    body = (
        '<h1 data-testid="orders-title">Orders</h1>'
        f'<p data-testid="orders-total">{int(listing["total"])} orders</p>'
        '<table data-testid="orders-table"><thead><tr><th>Order</th><th>SKU</th><th>Status</th>'
        f"<th>Shipped / Ordered</th></tr></thead><tbody>{rows}</tbody></table>"
    )
    return _page("Orders", body)


def not_found_page() -> str:
    return _page("Not found", '<h1 data-testid="not-found">Order not found</h1>')
