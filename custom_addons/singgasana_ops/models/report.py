from datetime import date, datetime, time

import pytz

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .master import require_role


class MonthlyReport(models.Model):
    _name = "ss.monthly.report"
    _description = "Rekap operasional bulanan"
    _order = "period desc"

    name = fields.Char("Periode", compute="_compute_name", store=True)
    period = fields.Date("Bulan laporan", required=True, default=lambda self: fields.Date.context_today(self).replace(day=1))
    generated_at = fields.Datetime("Terakhir dihitung", readonly=True)
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.ref("base.IDR"))
    booking_count = fields.Integer("Jumlah booking", readonly=True)
    cancelled_count = fields.Integer("Pembatalan", readonly=True)
    event_count = fields.Integer("Acara disetujui", readonly=True)
    ticket_count = fields.Integer("Tiket kolam", readonly=True)
    revenue = fields.Monetary("Penerimaan pembayaran", readonly=True)
    outstanding = fields.Monetary("Sisa tagihan reservasi", readonly=True)
    line_ids = fields.One2many("ss.monthly.line", "report_id", string="Rekap per layanan", readonly=True)

    @api.depends("period")
    def _compute_name(self):
        months = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober", "November", "Desember"]
        for rec in self:
            rec.name = f"{months[rec.period.month - 1]} {rec.period.year}" if rec.period else "Rekap baru"

    @api.constrains("period")
    def _check_period(self):
        if any(rec.period.day != 1 for rec in self):
            raise ValidationError("Pilih tanggal 1 pada bulan yang akan direkap.")

    def action_refresh(self):
        require_role(self.env, "administration")
        for rec in self:
            start = rec.period
            end = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
            tz = pytz.timezone("Asia/Bangkok")
            utc_start = tz.localize(datetime.combine(start, time.min)).astimezone(pytz.UTC).replace(tzinfo=None)
            utc_end = tz.localize(datetime.combine(end, time.min)).astimezone(pytz.UTC).replace(tzinfo=None)
            reservations = self.env["ss.reservation"].sudo().search([("start", ">=", utc_start), ("start", "<", utc_end)])
            payments = self.env["ss.payment"].sudo().search([("date", ">=", start), ("date", "<", end)])
            sales = self.env["ss.ticket.sale"].sudo().search([("date", ">=", utc_start), ("date", "<", utc_end)])
            lines = []
            facilities = reservations.mapped("facility_id") | payments.mapped("reservation_id.facility_id")
            for facility in facilities:
                rows = reservations.filtered(lambda r: r.facility_id == facility)
                valid = rows.filtered(lambda r: r.state in ("confirmed", "done"))
                receipt = payments.filtered(lambda p: p.reservation_id.facility_id == facility)
                lines.append((0, 0, {"service": facility.name, "bookings": len(valid.filtered(lambda r: r.kind == "booking")), "events": len(valid.filtered(lambda r: r.kind == "event")), "cancellations": len(rows.filtered(lambda r: r.state == "cancelled")), "revenue": sum(receipt.mapped("amount"))}))
            lines.append((0, 0, {"service": "Tiket kolam renang", "tickets": sum(sales.mapped("ticket_count")), "revenue": sum(sales.mapped("total"))}))
            rec.write({"booking_count": len(reservations.filtered(lambda r: r.kind == "booking" and r.state in ("confirmed", "done"))), "cancelled_count": len(reservations.filtered(lambda r: r.state == "cancelled")), "event_count": len(reservations.filtered(lambda r: r.kind == "event" and r.state in ("confirmed", "done"))), "ticket_count": sum(sales.mapped("ticket_count")), "revenue": sum(payments.mapped("amount")) + sum(sales.mapped("total")), "outstanding": sum(reservations.filtered(lambda r: r.state in ("confirmed", "done")).mapped("balance")), "generated_at": fields.Datetime.now(), "line_ids": [(5, 0, 0)] + lines})

    def action_chart(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": "Pendapatan per layanan • " + self.name, "res_model": "ss.monthly.line", "view_mode": "graph,pivot,tree", "domain": [("report_id", "=", self.id)]}

    def action_print(self):
        return self.env.ref("singgasana_ops.action_monthly_pdf").report_action(self)

    @api.model
    def initialize_sample_report(self):
        self.env.ref("singgasana_ops.sample_report").action_refresh()


class MonthlyLine(models.Model):
    _name = "ss.monthly.line"
    _description = "Rincian rekap per layanan"

    report_id = fields.Many2one("ss.monthly.report", required=True, ondelete="cascade", string="Periode")
    service = fields.Char("Layanan", required=True)
    bookings = fields.Integer("Booking")
    events = fields.Integer("Acara")
    cancellations = fields.Integer("Pembatalan")
    tickets = fields.Integer("Tiket")
    currency_id = fields.Many2one(related="report_id.currency_id")
    revenue = fields.Monetary("Penerimaan")
