from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .master import require_role


class CashSession(models.Model):
    _name = "ss.cash.session"
    _description = "Sesi kasir dan pencocokan harian"
    _inherit = "mail.thread"
    _order = "date desc, id desc"

    name = fields.Char("Nomor sesi", default="Baru", readonly=True, copy=False)
    date = fields.Date("Tanggal", default=fields.Date.context_today, required=True)
    cashier_id = fields.Many2one("res.users", string="Kasir", default=lambda self: self.env.user, required=True)
    checker_id = fields.Many2one("res.users", string="Pemeriksa", readonly=True)
    sale_ids = fields.One2many("ss.ticket.sale", "session_id", string="Transaksi tiket")
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.ref("base.IDR"))
    total = fields.Monetary("Total penjualan", compute="_compute_totals", store=True)
    cash_total = fields.Monetary("Tunai menurut sistem", compute="_compute_totals", store=True)
    noncash_total = fields.Monetary("Transfer & QRIS", compute="_compute_totals", store=True)
    ticket_count = fields.Integer("Tiket terjual", compute="_compute_totals", store=True)
    cash_received = fields.Monetary("Uang tunai diterima", tracking=True)
    difference = fields.Monetary("Selisih tunai", compute="_compute_totals", store=True)
    notes = fields.Text("Keterangan selisih / pemeriksaan", tracking=True)
    state = fields.Selection([("open", "Terbuka"), ("closed", "Menunggu pemeriksaan"), ("matched", "Cocok"), ("difference", "Ada selisih")], string="Status pencocokan", default="open", required=True, tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals["name"] = self.env["ir.sequence"].next_by_code("ss.session")
        return super().create(vals_list)

    @api.depends("sale_ids.total", "sale_ids.method", "sale_ids.ticket_count", "cash_received")
    def _compute_totals(self):
        for rec in self:
            rec.total = sum(rec.sale_ids.mapped("total"))
            rec.cash_total = sum(rec.sale_ids.filtered(lambda s: s.method == "cash").mapped("total"))
            rec.noncash_total = rec.total - rec.cash_total
            rec.ticket_count = sum(rec.sale_ids.mapped("ticket_count"))
            rec.difference = rec.cash_received - rec.cash_total

    def action_close(self):
        require_role(self.env, "cashier")
        if any(rec.state != "open" for rec in self):
            raise UserError("Hanya sesi terbuka yang dapat ditutup.")
        if any(rec.cash_received < 0 for rec in self):
            raise ValidationError("Uang tunai diterima tidak boleh negatif.")
        self.write({"state": "closed"})

    def action_check(self):
        require_role(self.env, "finance")
        for rec in self:
            if rec.state != "closed":
                raise UserError("Tutup sesi terlebih dahulu sebelum pencocokan.")
            if abs(rec.difference) > 0.01 and not rec.notes:
                raise ValidationError("Isi keterangan untuk sesi yang memiliki selisih.")
            rec.write({"state": "matched" if abs(rec.difference) < 0.01 else "difference", "checker_id": self.env.uid})

    def action_sale(self):
        self.ensure_one()
        if self.state != "open":
            raise UserError("Sesi sudah ditutup.")
        return {"type": "ir.actions.act_window", "res_model": "ss.ticket.sale", "view_mode": "form", "name": "Penjualan tiket kolam", "context": {"default_session_id": self.id}}


class TicketSale(models.Model):
    _name = "ss.ticket.sale"
    _description = "Transaksi penjualan tiket kolam"
    _order = "date desc, id desc"

    name = fields.Char("Nomor transaksi", default="Baru", readonly=True, copy=False)
    session_id = fields.Many2one("ss.cash.session", string="Sesi kasir", required=True, ondelete="restrict", domain=[("state", "=", "open")])
    date = fields.Datetime("Waktu transaksi", default=fields.Datetime.now, required=True)
    cashier_id = fields.Many2one(related="session_id.cashier_id", string="Kasir", store=True)
    method = fields.Selection([("cash", "Tunai"), ("transfer", "Transfer bank"), ("qris", "QRIS")], string="Metode pembayaran", default="cash", required=True)
    line_ids = fields.One2many("ss.ticket.line", "sale_id", string="Rincian tiket", copy=True)
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.ref("base.IDR"))
    total = fields.Monetary("Total pembayaran", compute="_compute_total", store=True)
    ticket_count = fields.Integer("Jumlah tiket", compute="_compute_total", store=True)
    offline_note_id = fields.Many2one("ss.offline.note", string="Nomor catatan sementara", ondelete="restrict", copy=False)

    _sql_constraints = [("unique_offline_note", "unique(offline_note_id)", "Catatan sementara ini sudah memiliki transaksi tiket.")]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals["name"] = self.env["ir.sequence"].next_by_code("ss.ticket")
        records = super().create(vals_list)
        for rec in records:
            if not rec.line_ids:
                raise ValidationError("Tambahkan minimal satu jenis tiket.")
            if rec.offline_note_id:
                rec.offline_note_id.write({"sale_id": rec.id, "state": "entered"})
        return records

    def write(self, vals):
        if any(rec.session_id.state != "open" for rec in self):
            raise UserError("Transaksi pada sesi tertutup tidak dapat diubah.")
        result = super().write(vals)
        if any(not rec.line_ids for rec in self):
            raise ValidationError("Tambahkan minimal satu jenis tiket.")
        return result

    @api.depends("line_ids.subtotal", "line_ids.quantity")
    def _compute_total(self):
        for rec in self:
            rec.total = sum(rec.line_ids.mapped("subtotal"))
            rec.ticket_count = sum(rec.line_ids.mapped("quantity"))

    @api.constrains("session_id", "offline_note_id")
    def _check_session(self):
        for rec in self:
            self.env.cr.execute("SELECT id FROM ss_cash_session WHERE id = %s FOR UPDATE", [rec.session_id.id])
            if rec.session_id.state != "open":
                raise ValidationError("Sesi kasir sudah ditutup. Transaksi baru tidak dapat ditambahkan.")
            if rec.offline_note_id and rec.offline_note_id.kind != "ticket":
                raise ValidationError("Pilih catatan sementara jenis penjualan tiket.")

    def action_receipt(self):
        return self.env.ref("singgasana_ops.action_ticket_receipt").report_action(self)


class TicketLine(models.Model):
    _name = "ss.ticket.line"
    _description = "Rincian tiket terjual"

    sale_id = fields.Many2one("ss.ticket.sale", required=True, ondelete="cascade")
    ticket_type_id = fields.Many2one("ss.ticket.type", string="Jenis tiket", required=True, ondelete="restrict")
    quantity = fields.Integer("Jumlah", default=1, required=True)
    price = fields.Monetary("Harga satuan", required=True)
    currency_id = fields.Many2one(related="sale_id.currency_id")
    subtotal = fields.Monetary("Subtotal", compute="_compute_subtotal", store=True)

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if any(rec.sale_id.session_id.state != "open" for rec in lines):
            raise UserError("Rincian tidak dapat ditambahkan pada sesi tertutup.")
        return lines

    @api.onchange("ticket_type_id")
    def _onchange_ticket(self):
        self.price = self.ticket_type_id.price

    @api.depends("price", "quantity")
    def _compute_subtotal(self):
        for rec in self:
            rec.subtotal = rec.quantity * rec.price

    @api.constrains("quantity", "price")
    def _check_quantity(self):
        if any(rec.quantity <= 0 or rec.price <= 0 for rec in self):
            raise ValidationError("Jumlah dan harga tiket harus lebih dari nol.")

    def write(self, vals):
        if any(rec.sale_id.session_id.state != "open" for rec in self):
            raise UserError("Rincian pada sesi kasir tertutup tidak dapat diubah.")
        return super().write(vals)

    def unlink(self):
        if any(rec.sale_id.session_id.state != "open" for rec in self):
            raise UserError("Rincian pada sesi kasir tertutup tidak dapat dihapus.")
        return super().unlink()
