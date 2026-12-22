"""Ready-to-serve board for waiters (captains).

The kitchen only cooks: it marks tickets "Start cooking" → "Mark ready". Ready
food then lands here, in the section of the waiter who looks after the order
(the staff member who took or accepted it, or who holds the table). The waiter
marks it "Picked up" at the pass and "Served" at the table. Delivery orders
are handed to riders from Home Delivery instead.
"""
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.permissions import restaurant_required
from core.utils import log_activity

from ..models import Order, OrderItem
from ..services import sync_order_status_from_items
from .common import get_order

SERVE_FLOW = {"ready": "picked", "picked": "served"}


def waiter_for(order):
    """The staff member responsible for serving an order."""
    if order.created_by_id:
        return order.created_by
    if order.table_id and order.table.locked_by_id:
        return order.table.locked_by
    return None


def _cards(restaurant):
    items = (
        OrderItem.objects.filter(order__restaurant=restaurant, kot_status__in=["ready", "picked"],
                                 order__status__in=Order.OPEN_STATUSES)
        .exclude(order__order_type="delivery")
        .select_related("order", "order__table", "order__table__locked_by", "order__created_by")
        .order_by("status_changed_at", "id")
    )
    cards = {}
    for it in items:
        c = cards.get(it.order_id)
        if c is None:
            o = it.order
            c = cards[it.order_id] = {"order": o, "items": [], "waiter": waiter_for(o),
                                      "since": it.status_changed_at or it.sent_at or it.created_at}
        c["items"].append(it)
    now = timezone.now()
    out = []
    for c in cards.values():
        statuses = {i.kot_status for i in c["items"]}
        c["stage"] = "ready" if "ready" in statuses else "picked"
        c["minutes"] = int((now - c["since"]).total_seconds() // 60)
        out.append(c)
    out.sort(key=lambda c: c["since"])
    return out


def serve_count(user):
    """Number of orders waiting for this waiter (for the sidebar badge)."""
    cards = _cards(user.restaurant)
    return sum(1 for c in cards if c["waiter"] is None or c["waiter"].pk == user.pk)


@restaurant_required("pos")
def serve(request):
    cards = _cards(request.restaurant)
    me = request.user
    show = request.GET.get("show") or ("mine" if me.role == "captain" else "all")
    mine = [c for c in cards if c["waiter"] and c["waiter"].pk == me.pk]
    unassigned = [c for c in cards if c["waiter"] is None]
    others = [c for c in cards if c["waiter"] and c["waiter"].pk != me.pk]
    sections = [("mine", "My tables", mine), ("unassigned", "No waiter yet", unassigned)]
    if show == "all":
        by_waiter = {}
        for c in others:
            by_waiter.setdefault(c["waiter"], []).append(c)
        sections += [(f"w{w.pk}", w.display_name, cs) for w, cs in by_waiter.items()]
    ctx = {"sections": sections, "show": show, "total": len(cards), "others_count": len(others),
           "my_count": len(mine) + len(unassigned),
           "ready_count": sum(1 for c in cards if c["stage"] == "ready")}
    if request.GET.get("partial"):
        return render(request, "restaurant/partials/serve_grid.html", ctx)
    return render(request, "restaurant/serve.html", ctx)


@restaurant_required("pos")
@require_POST
def serve_advance(request, pk):
    order = get_order(request, pk)
    action = request.POST.get("do") or request.POST.get("action") or "advance"
    now = timezone.now()
    items = order.items.filter(kot_status__in=list(SERVE_FLOW))
    if action == "served":
        n = items.update(kot_status="served", status_changed_at=now)
        msg = f"#{order.number}: {n} item(s) served."
    else:
        statuses = set(items.values_list("kot_status", flat=True))
        stage = "ready" if "ready" in statuses else "picked"
        n = items.filter(kot_status=stage).update(kot_status=SERVE_FLOW[stage], status_changed_at=now)
        msg = f"#{order.number}: {n} item(s) {'picked up' if stage == 'ready' else 'served'}."
    if order.created_by_id is None and request.user.role == "captain":
        order.created_by = request.user
        order.save(update_fields=["created_by"])
    sync_order_status_from_items(order)
    log_activity(request, "Food served" if action == "served" else "Food picked up", msg)
    if request.headers.get("x-requested-with") == "fetch":
        return HttpResponse("ok")
    messages.success(request, msg)
    nxt = request.POST.get("next", "")
    if nxt.startswith("/app/"):
        return redirect(nxt)
    return redirect("restaurant:serve")
