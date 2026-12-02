"""Reports: on screen, CSV, Excel and print. Admin-only (financial exports restricted to admins, PRD §24.3)."""
from __future__ import annotations

from flask import Blueprint, Response, abort, render_template, request

from app.extensions import db
from app.security.decorators import require_admin
from app.services import audit
from app.services import reports as svc

bp = Blueprint("reports", __name__, url_prefix="/reports")
bp.before_request(require_admin)


@bp.get("/")
def index():
    from sqlalchemy import select
    from app.models import Engagement
    groups: dict = {}
    for key, (_, title, group) in svc.REPORTS.items():
        if key not in svc.OPTION_REPORTS:
            groups.setdefault(group, []).append((key, title))
    engs = db.session.scalars(select(Engagement).where(Engagement.deleted_at.is_(None))
                              .order_by(Engagement.type, Engagement.start_date.desc().nullslast())).all()
    return render_template("reports/index.html", groups=groups, engs=engs, types=svc.TYPE_LABELS,
                           presets=svc.PRESETS)


@bp.get("/<key>")
def show(key: str):
    if key not in svc.REPORTS:
        abort(404)
    preset = request.args.get("period") or "this_fy"
    s, e, label = svc.period(preset, request.args.get("from"), request.args.get("to"))
    from app.utils.params import as_uuid
    opts = {}
    if key == "portfolio":
        opts["type"] = request.args.get("type") if request.args.get("type") in svc.TYPE_LABELS else None
    if key == "engagement":
        opts["engagement"] = as_uuid(request.args.get("engagement"))
        label = "Whole duration"
    rep = svc.run(key, s, e, **opts)
    fmt = request.args.get("format")
    if fmt in ("csv", "xlsx", "pdf"):
        audit.record("export", "report", None, module="reports",
                     refs={"report": key, "format": fmt, "period": label, **{k: str(v) for k, v in opts.items() if v}})
        db.session.commit()
        tag = (opts.get("type") or "") if key == "portfolio" else ""
        if key == "engagement" and rep.tables:
            tag = rep.title.split(" · ")[0]
        name = f"fynity-{key}{'-' + tag if tag else ''}-{s:%Y%m%d}-{e:%Y%m%d}" if key != "engagement" else f"fynity-{tag or 'report'}"
        if fmt == "pdf":
            return Response(svc.to_pdf(rep, label), mimetype="application/pdf",
                            headers={"Content-Disposition": f'attachment; filename="{name}.pdf"'})
        if fmt == "csv":
            return Response(svc.to_csv(rep), mimetype="text/csv",
                            headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
        return Response(svc.to_xlsx(rep, label),
                        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'})
    chart = None
    if rep.chart:
        top = max([max(a, b) for _, a, b in rep.chart] + [1])
        chart = [(lbl, a, b, float(a) / float(top), float(b) / float(top)) for lbl, a, b in rep.chart]
    from sqlalchemy import select
    from app.models import Engagement
    engs = db.session.scalars(select(Engagement).where(Engagement.deleted_at.is_(None))
                              .order_by(Engagement.type, Engagement.start_date.desc().nullslast())).all() if key == "engagement" else []
    return render_template("reports/show.html", rep=rep, key=key, preset=preset, label=label, s=s, e=e,
                           presets=svc.PRESETS, chart=chart, reports=svc.REPORTS, opts=opts, types=svc.TYPE_LABELS,
                           engs=engs)
