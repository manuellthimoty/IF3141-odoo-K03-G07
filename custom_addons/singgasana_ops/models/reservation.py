from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .master import require_role


class Reservation(models.Model):
    _name = "ss.reservation"
    _description = "Booking fasilitas dan pemesanan acara"
    _inherit = ["mail.thread"]
    _order = "start desc, id desc"

    name = fields.Char("Nomor reservasi", default="Baru", readonly=True, copy=False)
    kind = fields.Selection([("booking", "Booking fasilitas"), ("event", "Pemesanan acara")], string="Layanan", default="booking", required=True)
    customer_id = fields.Many2one("ss.customer", string="Pelanggan", required=True, ondelete="restrict", tracking=True)
    facility_id = fields.Many2one("ss.facility", string="Fasilitas", required=True, ondelete="restrict", tracking=True)
    title = fields.Char("Nama acara")
    start = fields.Datetime("Mulai", required=True, tracking=True)
    stop = fields.Datetime("Selesai", required=True, tracking=True)
    booking_type = fields.Selection([("retail", "Ritel"), ("member", "Membership")], string="Jenis booking", default="retail", required=True)
    duration = fields.Float("Durasi (jam)", compute="_compute_total", store=True)
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.ref("base.IDR"))
    rate = fields.Monetary("Tarif per jam", required=True)
    participants = fields.Integer("Jumlah peserta", default=1)
    catering_package = fields.Char("Paket konsumsi")
    catering_price = fields.Monetary("Harga konsumsi / orang")
    notes = fields.Text("Catatan khusus")
    total = fields.Monetary("Total tagihan", compute="_compute_total", store=True)
    payment_ids = fields.One2many("ss.payment", "reservation_id", string="Riwayat pembayaran")
    paid = fields.Monetary("Sudah dibayar", compute="_compute_payment", store=True)
    balance = fields.Monetary("Sisa tagihan", compute="_compute_payment", store=True)
    payment_state = fields.Selection([("unpaid", "Belum dibayar"), ("partial", "DP"), ("paid", "Lunas")], string="Status pembayaran", compute="_compute_payment", store=True)
    state = fields.Selection([("draft", "Draf"), ("pending", "Menunggu persetujuan"), ("confirmed", "Dikonfirmasi"), ("done", "Selesai"), ("rejected", "Ditolak"), ("cancelled", "Batal")], string="Status", default="draft", required=True, tracking=True)
    cancel_reason = fields.Text("Alasan pembatalan / penolakan", tracking=True)
    creator_id = fields.Many2one("res.users", string="Dicatat oleh", default=lambda self: self.env.user, readonly=True)
    approver_id = fields.Many2one("res.users", string="Disetujui oleh", readonly=True)
    offline_note_id = fields.Many2one("ss.offline.note", string="Nomor catatan sementara", ondelete="restrict", copy=False)

    _sql_constraints = [("unique_offline_note", "unique(offline_note_id)", "Catatan sementara ini sudah memiliki transaksi booking.")]

    @api.depends("name", "customer_id.name")
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = f"{rec.name} · {rec.customer_id.name}" if rec.customer_id else rec.name

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not self.env.su and vals.get("state", "draft") != "draft":
                require_role(self.env)
            vals["creator_id"] = vals.get("creator_id", self.env.uid) if self.env.su else self.env.uid
            if vals.get("name", "Baru") == "Baru":
                vals["name"] = self.env["ir.sequence"].next_by_code("ss.event" if vals.get("kind", self.env.context.get("default_kind")) == "event" else "ss.booking")
        records = super().create(vals_list)
        for rec in records.filtered("offline_note_id"):
            rec.offline_note_id.write({"reservation_id": rec.id, "state": "entered"})
        return records

    def write(self, vals):
        if not self.env.su:
            if "kind" in vals and any(rec.kind != vals["kind"] for rec in self):
                raise UserError("Jenis layanan reservasi tidak dapat diubah setelah dibuat.")
            if "state" in vals:
                for rec in self:
                    if rec.kind == "event" and vals["state"] in ("confirmed", "rejected", "cancelled"):
                        require_role(self.env)
                    elif rec.kind == "booking":
                        require_role(self.env, "registration")
            if {"approver_id", "creator_id"} & vals.keys():
                require_role(self.env)
        return super().write(vals)

    @api.onchange("facility_id")
    def _onchange_facility(self):
        self.rate = self.facility_id.rate

    @api.depends("start", "stop", "rate", "kind", "participants", "catering_price")
    def _compute_total(self):
        for rec in self:
            rec.duration = max((rec.stop - rec.start).total_seconds() / 3600, 0) if rec.stop and rec.start else 0
            rec.total = rec.duration * rec.rate + (rec.participants * rec.catering_price if rec.kind == "event" else 0)

    @api.depends("total", "payment_ids.amount")
    def _compute_payment(self):
        for rec in self:
            rec.paid = sum(rec.payment_ids.mapped("amount"))
            rec.balance = rec.total - rec.paid
            rec.payment_state = "paid" if rec.total > 0 and rec.balance <= 0.01 else "partial" if rec.paid else "unpaid"

    @api.constrains("start", "stop", "facility_id", "state", "rate", "participants", "catering_price", "kind", "paid", "total", "offline_note_id", "cancel_reason")
    def _check_reservation(self):
        for rec in self:
            if rec.stop <= rec.start:
                raise ValidationError("Waktu selesai harus setelah waktu mulai.")
            if rec.rate < 0 or rec.catering_price < 0 or rec.participants <= 0:
                raise ValidationError("Tarif tidak boleh negatif dan jumlah peserta harus lebih dari nol.")
            if rec.kind == "event" and rec.facility_id.category != "hall":
                raise ValidationError("Pemesanan acara harus menggunakan ruang serbaguna.")
            if rec.total < rec.paid:
                raise ValidationError("Total tagihan tidak boleh lebih kecil dari pembayaran yang sudah diterima.")
            if rec.offline_note_id and rec.offline_note_id.kind != "booking":
                raise ValidationError("Pilih catatan sementara jenis booking.")
            if rec.state in ("cancelled", "rejected") and not (rec.cancel_reason or "").strip():
                raise ValidationError("Alasan pembatalan / penolakan wajib diisi.")
            if rec.state in ("confirmed", "done"):
                # Serialize confirmations for this facility, including concurrent requests.
                self.env.cr.execute("SELECT id FROM ss_facility WHERE id = %s FOR UPDATE", [rec.facility_id.id])
                overlap = self.sudo().search_count([("id", "!=", rec.id), ("facility_id", "=", rec.facility_id.id), ("state", "in", ["confirmed", "done"]), ("start", "<", rec.stop), ("stop", ">", rec.start)])
                if overlap:
                    raise ValidationError("Jadwal bentrok. Fasilitas sudah dipesan pada rentang waktu tersebut. Pilih slot lain.")

    def action_confirm(self):
        require_role(self.env, "registration")
        if any(rec.kind != "booking" or rec.state != "draft" for rec in self):
            raise UserError("Hanya booking draf yang dapat dikonfirmasi.")
        self.write({"state": "confirmed"})

    def action_submit(self):
        require_role(self.env, "marketing")
        if any(rec.kind != "event" or rec.state != "draft" for rec in self):
            raise UserError("Hanya pemesanan acara draf yang dapat diajukan.")
        self.write({"state": "pending"})

    def action_approve(self):
        require_role(self.env)
        if any(rec.kind != "event" or rec.state != "pending" for rec in self):
            raise UserError("Pemesanan harus menunggu persetujuan.")
        self.write({"state": "confirmed", "approver_id": self.env.uid})

    def action_finish(self):
        require_role(self.env, "registration", "marketing")
        if any(rec.state != "confirmed" for rec in self):
            raise UserError("Hanya reservasi terkonfirmasi yang dapat diselesaikan.")
        self.write({"state": "done"})

    def action_cancel_wizard(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": "Pembatalan / penolakan reservasi", "res_model": "ss.cancel.wizard", "view_mode": "form", "target": "new", "context": {"default_reservation_id": self.id}}

    def action_payment(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": "Catat pembayaran", "res_model": "ss.payment", "view_mode": "form", "target": "new", "context": {"default_reservation_id": self.id, "default_amount": self.balance}}


class CancelWizard(models.TransientModel):
    _name = "ss.cancel.wizard"
    _description = "Konfirmasi pembatalan reservasi"

    reservation_id = fields.Many2one("ss.reservation", string="Reservasi", required=True, readonly=True)
    reason = fields.Text("Alasan", required=True)

    def action_confirm(self):
        self.ensure_one()
        reservation = self.reservation_id
        if reservation.kind == "event":
            require_role(self.env)
        else:
            require_role(self.env, "registration")
        if reservation.state not in ("draft", "pending", "confirmed"):
            raise UserError("Reservasi ini tidak dapat dibatalkan atau ditolak lagi.")
        if not self.reason.strip():
            raise ValidationError("Alasan wajib diisi.")
        reservation.write({"state": "rejected" if reservation.state == "pending" else "cancelled", "cancel_reason": self.reason})
        return {"type": "ir.actions.act_window_close"}


class Payment(models.Model):
    _name = "ss.payment"
    _description = "Pembayaran pelanggan"
    _order = "date desc, id desc"

    name = fields.Char("Nomor pembayaran", default="Baru", readonly=True, copy=False)
    reservation_id = fields.Many2one("ss.reservation", string="Booking / pemesanan acara", required=True, ondelete="restrict", domain=[("state", "in", ["confirmed", "done"])])
    customer_id = fields.Many2one(related="reservation_id.customer_id", string="Pelanggan", store=True)
    date = fields.Date("Tanggal bayar", required=True, default=fields.Date.context_today)
    currency_id = fields.Many2one("res.currency", related="reservation_id.currency_id")
    amount = fields.Monetary("Nominal", required=True)
    method = fields.Selection([("cash", "Tunai"), ("transfer", "Transfer bank"), ("qris", "QRIS")], string="Metode pembayaran", default="transfer", required=True)
    payment_type = fields.Selection([("dp", "DP"), ("settlement", "Pelunasan")], string="Jenis pembayaran", default="dp", required=True)
    receiver_id = fields.Many2one("res.users", string="Petugas penerima", default=lambda self: self.env.user, readonly=True)
    reference = fields.Char("Referensi pembayaran")

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals["name"] = self.env["ir.sequence"].next_by_code("ss.payment")
            vals["receiver_id"] = self.env.uid
        return super().create(vals_list)

    @api.constrains("amount", "reservation_id")
    def _check_amount(self):
        for rec in self:
            self.env.cr.execute("SELECT id FROM ss_reservation WHERE id = %s FOR UPDATE", [rec.reservation_id.id])
            rec.reservation_id.invalidate_recordset(["payment_ids", "paid", "balance"])
            if rec.amount <= 0:
                raise ValidationError("Nominal pembayaran harus lebih dari nol.")
            if rec.reservation_id.state not in ("confirmed", "done"):
                raise ValidationError("Pembayaran hanya untuk reservasi terkonfirmasi atau selesai.")
            total_paid = sum(self.search([("reservation_id", "=", rec.reservation_id.id)]).mapped("amount"))
            if total_paid > rec.reservation_id.total + 0.01:
                raise ValidationError("Nominal pembayaran melebihi sisa tagihan.")
