from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .master import require_role


class Purchase(models.Model):
    _name = "ss.purchase"
    _description = "Penawaran dan pengadaan barang"
    _inherit = "mail.thread"
    _order = "date desc, id desc"

    name = fields.Char("Nomor pengadaan", default="Baru", readonly=True, copy=False)
    supplier_id = fields.Many2one("ss.supplier", string="Supplier", required=True, ondelete="restrict")
    date = fields.Date("Tanggal", required=True, default=fields.Date.context_today)
    division = fields.Selection([("cafe", "Cafe & katering"), ("facility", "Fasilitas olahraga"), ("general", "Operasional umum")], string="Divisi pemesan", required=True, default="general")
    requester_id = fields.Many2one("res.users", string="Pemohon", default=lambda self: self.env.user, readonly=True)
    approver_id = fields.Many2one("res.users", string="Penyetuju", readonly=True)
    accountant_id = fields.Many2one("res.users", string="Dicatat akunting", readonly=True)
    booked_date = fields.Date("Tanggal pembukuan", readonly=True)
    reference = fields.Char("Referensi bukti transaksi")
    notes = fields.Text("Kebutuhan / catatan penawaran")
    rejection_reason = fields.Text("Alasan penolakan")
    line_ids = fields.One2many("ss.purchase.line", "purchase_id", string="Rincian barang", copy=True)
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.ref("base.IDR"))
    total = fields.Monetary("Total pengadaan", compute="_compute_total", store=True)
    state = fields.Selection([("draft", "Penawaran / draf"), ("pending", "Menunggu persetujuan"), ("approved", "Disetujui"), ("rejected", "Ditolak"), ("booked", "Dibukukan")], string="Status", default="draft", required=True, tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals["name"] = self.env["ir.sequence"].next_by_code("ss.purchase")
        return super().create(vals_list)

    @api.depends("line_ids.subtotal")
    def _compute_total(self):
        for rec in self:
            rec.total = sum(rec.line_ids.mapped("subtotal"))

    def write(self, vals):
        if not self.env.su:
            if vals.get("state") in ("approved", "rejected") or "approver_id" in vals:
                require_role(self.env)
            if vals.get("state") == "booked" or {"accountant_id", "booked_date"} & vals.keys():
                require_role(self.env, "accountant")
            if {"supplier_id", "division", "line_ids"} & vals.keys() and any(rec.state != "draft" for rec in self):
                raise UserError("Isi pengadaan hanya dapat diubah ketika masih draf.")
        return super().write(vals)

    def action_submit(self):
        require_role(self.env, "administration", "marketing", "cafe")
        if any(rec.state != "draft" or not rec.line_ids for rec in self):
            raise UserError("Lengkapi rincian barang pada draf sebelum mengajukan.")
        self.write({"state": "pending"})

    def action_approve(self):
        require_role(self.env)
        if any(rec.state != "pending" for rec in self):
            raise UserError("Pengadaan harus menunggu persetujuan.")
        self.write({"state": "approved", "approver_id": self.env.uid})

    def action_reject(self):
        require_role(self.env)
        if any(rec.state != "pending" or not rec.rejection_reason for rec in self):
            raise UserError("Isi alasan penolakan pada pengadaan yang menunggu persetujuan.")
        self.write({"state": "rejected", "approver_id": self.env.uid})

    def action_book(self):
        require_role(self.env, "accountant")
        if any(rec.state != "approved" or not rec.reference for rec in self):
            raise UserError("Pengadaan harus disetujui dan referensi bukti transaksi wajib diisi.")
        self.write({"state": "booked", "accountant_id": self.env.uid, "booked_date": fields.Date.context_today(self)})


class PurchaseLine(models.Model):
    _name = "ss.purchase.line"
    _description = "Rincian barang pengadaan"

    purchase_id = fields.Many2one("ss.purchase", string="Pengadaan", required=True, ondelete="cascade")
    supplier_id = fields.Many2one(related="purchase_id.supplier_id", store=True, string="Supplier")
    date = fields.Date(related="purchase_id.date", store=True, string="Tanggal")
    state = fields.Selection(related="purchase_id.state", store=True, string="Status")
    item_id = fields.Many2one("ss.item", string="Barang", required=True, ondelete="restrict")
    unit = fields.Char(related="item_id.unit", string="Satuan")
    quantity = fields.Float("Jumlah", default=1, required=True)
    price = fields.Monetary("Harga satuan", required=True)
    currency_id = fields.Many2one(related="purchase_id.currency_id")
    subtotal = fields.Monetary("Subtotal", compute="_compute_subtotal", store=True)

    def write(self, vals):
        if not self.env.su and any(rec.purchase_id.state != "draft" for rec in self):
            raise UserError("Rincian pengadaan yang sudah diajukan tidak dapat diubah.")
        return super().write(vals)

    def unlink(self):
        if not self.env.su and any(rec.purchase_id.state != "draft" for rec in self):
            raise UserError("Rincian pengadaan yang sudah diajukan tidak dapat dihapus.")
        return super().unlink()

    @api.depends("price", "quantity")
    def _compute_subtotal(self):
        for rec in self:
            rec.subtotal = rec.quantity * rec.price

    @api.constrains("quantity", "price")
    def _check_values(self):
        if any(rec.quantity <= 0 or rec.price < 0 for rec in self):
            raise ValidationError("Jumlah harus lebih dari nol dan harga tidak boleh negatif.")
