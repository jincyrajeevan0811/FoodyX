"""Guest-facing pages: QR table menu, online store and order tracking."""
import json

from django.conf import settings as dj_settings
from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from core.razorpay import RazorpayError, create_order, to_paise, verify_payment_signature
from core.utils import log_activity
from restaurant.models import Coupon, Order, Restaurant, Table, WaiterCall
from restaurant.services import (
    accept_order, get_or_create_customer, merge_pending_into, parse_cart, record_payments, table_parties,
)
from restaurant.views.common import menu_payload


def _restaurant_open(r):
    sub = getattr(r, "subscription", None)
    return r.is_active and r.access_granted and sub is not None and sub.is_live


def _offers(r):
    from django.db.models import Q
    from django.utils import timezone

    today = timezone.localdate()
    return list(
        Coupon.objects.filter(restaurant=r, is_active=True)
        .filter(Q(valid_until__isnull=True) | Q(valid_until__gte=today))[:6]
    )


def _bill_info(r, mode):
    return {
        "gst": float(r.gst_percent) if r.charge_gst else 0,
        "service": float(r.service_charge_percent) if mode == "table" else 0,
        "delivery_fee": float(r.delivery_fee),
        "min_order": float(r.min_order_amount),
    }


def _remember(request, order):
    ids = request.session.get("my_orders", [])
    ids = [str(order.public_id)] + [i for i in ids if i != str(order.public_id)]
    request.session["my_orders"] = ids[:10]


# ----------------------------------------------------------- QR ordering
def _parties_for_guest(request, table):
    """Parties already ordering at this table, split into the guest's own and others'."""
    mine_ids = set(request.session.get("my_orders", []))
    own, others = [], []
    for p in table_parties(table):
        members = p.diner_names
        # A party is "mine" when I placed its first order or joined it.
        is_mine = str(p.public_id) in mine_ids or p.merged_orders.filter(public_id__in=mine_ids).exists() \
            or p.join_requests.filter(public_id__in=mine_ids).exists()
        entry = {"order": p, "label": p.party_label or (members[0] if members else f"Order #{p.number}"),
                 "members": members}
        (own if is_mine else others).append(entry)
    return own, others


def table_menu(request, token):
    table = get_object_or_404(Table.objects.select_related("restaurant", "area"), qr_token=token)
    r = table.restaurant
    if not (r.is_active and r.access_granted):
        raise Http404
    can_order = _restaurant_open(r) and r.qr_ordering_enabled and r.has_feature("qr_ordering")
    my_orders = Order.objects.filter(public_id__in=request.session.get("my_orders", []), table=table)
    own, others = _parties_for_guest(request, table)
    return render(request, "storefront/menu.html", {
        "r": r, "table": table, "menu": menu_payload(r, online_only=False), "can_order": can_order,
        "mode": "table", "my_orders": my_orders[:3],
        "post_url": request.path + "order/",
        "offers": [], "bill": _bill_info(r, "table"),
        # Join-or-separate is offered only when someone else is already ordering here.
        "other_parties": others, "own_party": own[0] if own else None,
    })


@require_POST
def table_order(request, token):
    table = get_object_or_404(Table.objects.select_related("restaurant", "area"), qr_token=token)
    r = table.restaurant
    if not (_restaurant_open(r) and r.qr_ordering_enabled and r.has_feature("qr_ordering")):
        messages.error(request, "Ordering from the table is not available right now. Please ask our staff.")
        return redirect("storefront:table_menu", token=token)
    try:
        cart = parse_cart(r, json.loads(request.POST.get("cart") or "[]"))
    except ValueError:
        cart = []
    if not cart:
        messages.error(request, "Your cart is empty.")
        return redirect("storefront:table_menu", token=token)
    name = request.POST.get("name", "").strip()[:60]
    phone = request.POST.get("phone", "").strip()[:15]
    if len(name) < 2:
        messages.error(request, "Please enter your name before placing the order.")
        return redirect("storefront:table_menu", token=token)

    # Join an existing party at this table, or keep a separate one.
    own, others = _parties_for_guest(request, table)
    choice = request.POST.get("join", "")
    target, separate = None, False
    if choice == "separate":
        separate = True
    elif choice.isdigit():
        chosen = next((p["order"] for p in own + others if p["order"].pk == int(choice)), None)
        target = chosen
    elif own:
        target = own[0]["order"]  # ordering again: add to my own party
    elif others:
        messages.error(request, "Please choose whether to join the order already at this table or keep yours separate.")
        return redirect("storefront:table_menu", token=token)

    diner = name or "Guest"
    order = Order(
        restaurant=r, table=table, source="qr",
        order_type="room" if table.area and table.area.kind == "room" else "dine_in",
        status="awaiting", customer_name=name, customer_phone=phone,
        note=request.POST.get("note", "").strip()[:255],
        party_name=(target.party_label if target else diner)[:60],
        join_target=target, separate_party=separate,
    )
    if phone:
        order.customer = get_or_create_customer(r, phone, name)
    order.save()
    from restaurant.models import OrderItem

    for line in cart:
        mi = line["menu_item"]
        OrderItem.objects.create(order=order, menu_item=mi, name=mi.name, price=mi.price, qty=line["qty"],
                                 note=line["note"], diner=diner[:60], food_type=mi.food_type,
                                 station=mi.station, kot_status="pending")
    order.recalc()
    _remember(request, order)
    if target is not None and target.status == "awaiting":
        # The party's first order isn't accepted yet: send both together.
        merge_pending_into(order, target)
    elif r.qr_auto_accept:
        accept_order(order)
    return redirect("storefront:track", public_id=order.public_id)


@require_POST
def call_waiter(request, token):
    table = get_object_or_404(Table, qr_token=token)
    reason = request.POST.get("reason", "Call waiter")[:60]
    open_call = WaiterCall.objects.filter(table=table, resolved=False).first()
    if open_call is None:
        WaiterCall.objects.create(restaurant=table.restaurant, table=table, reason=reason)
    elif reason not in open_call.reason:
        open_call.reason = f"{open_call.reason} · {reason}"[-60:]
        open_call.save(update_fields=["reason"])
    if request.headers.get("x-requested-with") == "fetch":
        return JsonResponse({"ok": True})
    messages.success(request, "A waiter is on the way.")
    return redirect("storefront:table_menu", token=token)


# ---------------------------------------------------------- online store
def store(request, slug):
    r = get_object_or_404(Restaurant, slug=slug)
    if not (r.is_active and r.access_granted):
        raise Http404
    can_order = _restaurant_open(r) and r.online_ordering_enabled and r.has_feature("online_store")
    return render(request, "storefront/menu.html", {
        "r": r, "menu": menu_payload(r, online_only=True), "can_order": can_order, "mode": "store",
        "delivery_ok": r.has_feature("delivery"),
        "pay_online": r.online_payments_ready and r.has_feature("online_payments"),
        "post_url": request.path + "checkout/",
        "my_orders": Order.objects.filter(public_id__in=request.session.get("my_orders", []), restaurant=r)[:3],
        "offers": _offers(r) if r.has_feature("marketing") else [], "bill": _bill_info(r, "store"),
    })


@require_POST
def store_checkout(request, slug):
    r = get_object_or_404(Restaurant, slug=slug)
    if not (_restaurant_open(r) and r.online_ordering_enabled and r.has_feature("online_store")):
        messages.error(request, "Online ordering is closed right now.")
        return redirect("storefront:store", slug=slug)
    try:
        cart = parse_cart(r, json.loads(request.POST.get("cart") or "[]"))
    except ValueError:
        cart = []
    name = request.POST.get("name", "").strip()[:120]
    phone = request.POST.get("phone", "").strip()[:15]
    otype = "delivery" if request.POST.get("order_type") == "delivery" and r.has_feature("delivery") else "takeaway"
    address = request.POST.get("address", "").strip()
    pay_mode = request.POST.get("payment", "counter")
    errors = []
    if not cart:
        errors.append("Your cart is empty.")
    if not name or len("".join(c for c in phone if c.isdigit())) < 10:
        errors.append("Enter your name and a valid mobile number.")
    if otype == "delivery" and not address:
        errors.append("Enter the delivery address.")
    if errors:
        for e in errors:
            messages.error(request, e)
        return redirect("storefront:store", slug=slug)

    from restaurant.models import OrderItem

    order = Order(
        restaurant=r, source="online", order_type=otype, status="awaiting", customer_name=name,
        customer_phone=phone, delivery_address=address, note=request.POST.get("note", "").strip()[:255],
    )
    order.customer = get_or_create_customer(r, phone, name, address)
    order.save()
    for line in cart:
        mi = line["menu_item"]
        OrderItem.objects.create(order=order, menu_item=mi, name=mi.name, price=mi.price, qty=line["qty"],
                                 note=line["note"], food_type=mi.food_type, station=mi.station, kot_status="pending")
    order.recalc(save=False)
    code = request.POST.get("coupon", "").strip().upper()
    if code:
        coupon = Coupon.objects.filter(restaurant=r, code=code).first()
        if coupon and coupon.is_valid_for(order.subtotal):
            order.discount = coupon.discount_for(order.subtotal)
            order.coupon_code = coupon.code
            coupon.times_used += 1
            coupon.save(update_fields=["times_used"])
    order.recalc()
    if r.min_order_amount and order.subtotal < r.min_order_amount:
        order.delete()
        messages.error(request, f"Minimum order is ₹{r.min_order_amount}.")
        return redirect("storefront:store", slug=slug)
    _remember(request, order)
    if pay_mode == "online" and r.online_payments_ready and r.has_feature("online_payments"):
        order.pay_online = True
        order.save(update_fields=["pay_online"])
        return redirect("storefront:pay", public_id=order.public_id)
    if otype == "delivery" and pay_mode == "cod" and not r.accept_cash_on_delivery:
        messages.info(request, "Cash on delivery isn't available — please pay online or at pickup.")
    return redirect("storefront:track", public_id=order.public_id)


# -------------------------------------------------------- guest payments
def pay(request, public_id):
    order = get_object_or_404(Order.objects.select_related("restaurant"), public_id=public_id)
    r = order.restaurant
    if order.payment_status == "paid":
        return redirect("storefront:track", public_id=public_id)
    if not (r.online_payments_ready and r.has_feature("online_payments")):
        messages.error(request, "Online payment is not available. Please pay at the counter.")
        return redirect("storefront:track", public_id=public_id)
    if not order.razorpay_order_id:
        try:
            rp = create_order(r.razorpay_key_id, r.razorpay_key_secret, to_paise(order.balance), f"ord-{order.pk}",
                              {"restaurant": r.name, "order": order.number})
        except RazorpayError as exc:
            messages.error(request, f"Payment could not start: {exc}")
            return redirect("storefront:track", public_id=public_id)
        order.razorpay_order_id = rp["id"]
        order.save(update_fields=["razorpay_order_id"])
    return render(request, "storefront/pay.html", {"order": order, "r": r, "amount_paise": to_paise(order.balance)})


@require_POST
def pay_verify(request, public_id):
    order = get_object_or_404(Order.objects.select_related("restaurant"), public_id=public_id)
    r = order.restaurant
    ok = verify_payment_signature(
        request.POST.get("razorpay_order_id"), request.POST.get("razorpay_payment_id"),
        request.POST.get("razorpay_signature"), r.razorpay_key_secret,
    )
    if ok and request.POST.get("razorpay_order_id") == order.razorpay_order_id and order.payment_status != "paid":
        record_payments(order, [("razorpay", order.balance, None, request.POST.get("razorpay_payment_id", ""))], None)
        # An online-paid order is still prepared normally: keep it open.
        if order.status == "completed" and order.order_type != "delivery":
            order.status = "awaiting" if not order.items.exclude(kot_status="pending").exists() else "accepted"
            order.completed_at = None
            order.save(update_fields=["status", "completed_at"])
        messages.success(request, "Payment successful. Thank you!")
    elif not ok:
        messages.error(request, "Payment could not be verified. If money was deducted, the restaurant will confirm it.")
    return redirect("storefront:track", public_id=public_id)


# ---------------------------------------------------------------- track
STEPS = [
    ("awaiting", "Order placed", "📝"),
    ("accepted", "Accepted", "👍"),
    ("preparing", "Being prepared", "🍳"),
    ("ready", "Ready", "🛎️"),
    ("done", "Served / delivered", "😋"),
]


def _status_signature(main):
    """Changes whenever anything the guest sees on the tracking page changes."""
    parts = [main.status, main.payment_status, main.pay_preference or "", str(main.total)]
    parts += [f"{i}:{s}" for i, s in main.items.order_by("id").values_list("id", "kot_status")]
    if main.order_type == "delivery":
        parts.append(main.delivery_status or "")
    return "|".join(parts)


@never_cache
def track_status(request, public_id):
    order = get_object_or_404(Order, public_id=public_id)
    main = order.resolved()
    return JsonResponse({"sig": _status_signature(main), "status": main.status})


@never_cache
def track(request, public_id):
    order = get_object_or_404(Order.objects.select_related("restaurant", "table", "rider"), public_id=public_id)
    main = order.resolved()
    status = main.status
    if status in ("served", "completed") or main.delivery_status == "delivered":
        idx = len(STEPS)  # every step done, nothing in progress
    elif status == "out_for_delivery":
        idx = 4
    else:
        idx = {"awaiting": 0, "accepted": 1, "preparing": 2, "ready": 3}.get(status, 0)
    steps = [{"label": label, "emoji": emoji, "done": i < idx, "current": i == idx}
             for i, (_, label, emoji) in enumerate(STEPS)]
    if main.order_type == "delivery":
        steps[4]["label"] = "Out for delivery" if status == "out_for_delivery" else "Delivered"
    r = order.restaurant
    return render(request, "storefront/track.html", {
        "order": order, "main": main, "r": r, "steps": steps,
        "items": main.items.exclude(kot_status="cancelled"),
        "team": main.diner_names if main.table_id else [],
        "closed": status in ("cancelled", "rejected"),
        "can_pay_online": r.online_payments_ready and r.has_feature("online_payments") and main.payment_status != "paid"
                          and main.total > 0 and status not in ("cancelled", "rejected"),
        "debug": dj_settings.DEBUG,
        "upi_link": _upi_link(r, main),
        "sig": _status_signature(main),
        "progress": _progress(main),
    })


def _progress(order):
    items = [i for i in order.items.all() if i.kot_status not in ("cancelled", "pending")]
    total = sum(i.qty for i in items)
    if not total or order.status in ("awaiting", "completed", "cancelled", "rejected"):
        return None
    served = sum(i.qty for i in items if i.kot_status == "served")
    ready = sum(i.qty for i in items if i.kot_status in ("ready", "picked"))
    return {"total": total, "served": served, "ready": ready}


def _upi_link(r, order):
    """upi://pay deep link that opens the guest's UPI app with the amount filled in."""
    if not r.upi_id or order.payment_status == "paid" or order.balance <= 0:
        return ""
    from urllib.parse import urlencode

    return "upi://pay?" + urlencode({
        "pa": r.upi_id.strip(), "pn": (r.upi_name or r.name)[:50], "am": f"{order.balance:.2f}",
        "cu": "INR", "tn": f"{r.name} order {order.number}"[:50],
    })


@require_POST
def pay_choice(request, public_id):
    """Guest says how they will pay (UPI or cash). Staff see it on the bill and get a nudge."""
    order = get_object_or_404(Order.objects.select_related("restaurant", "table"), public_id=public_id)
    main = order.resolved()
    choice = request.POST.get("method", "")
    if choice not in dict(Order.PAY_PREFERENCES) or main.payment_status == "paid" \
            or main.status in ("cancelled", "rejected"):
        return redirect("storefront:track", public_id=public_id)
    changed = main.pay_preference != choice
    main.pay_preference = choice
    main.save(update_fields=["pay_preference", "updated_at"])
    label = "UPI" if choice == "upi" else "cash"
    if changed and main.table_id:
        reason = f"Bill · paying by {label}"
        call = WaiterCall.objects.filter(table=main.table, resolved=False).first()
        if call is None:
            WaiterCall.objects.create(restaurant=main.restaurant, table=main.table, reason=reason)
        else:
            call.reason = reason
            call.save(update_fields=["reason"])
    if changed:
        log_activity(None, "Guest payment choice", f"#{main.number}: paying by {label}", restaurant=main.restaurant)
    messages.success(request, "Thanks! " + ("Tap “Pay with UPI app” below, or scan at the counter." if choice == "upi"
                                             else "Our staff will collect cash from you."))
    return redirect("storefront:track", public_id=public_id)
