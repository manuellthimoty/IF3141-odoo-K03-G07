from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .master import require_role


class OfflineNote(models.Model):
    _name = "ss.offline.note"
    _description = "Pemasukan dan pemeriksaan catatan sementara"
    _inherit = "mail.thread"
    _order = "name"

    name = fields.Char("Nomor catatan sementara", required=True, copy=False, help="Salin nomor yang tertulis pada lembar manual, contoh CT-20261113-001.")
    kind = fields.Selection([("booking", "Booking fasilitas"), ("ticket", "Penjualan tiket kolam")], string="Jenis transaksi", required=True, default="booking")
    recorded_at = fields.Datetime("Waktu pada catatan", required=True, default=fields.Datetime.now)
    user_id = fields.Many2one("res.users", string="Petugas input", default=lambda self: self.env.user, readonly=True)
    content = fields.Text("Isi catatan manual", required=True)
    reservation_id = fields.Many2one("ss.reservation", string="Booking hasil input", readonly=True)
    sale_id = fields.Many2one("ss.ticket.sale", string="Penjualan hasil input", readonly=True)
    checker_id = fields.Many2one("res.users", string="Diperiksa oleh", readonly=True)
    verification_notes = fields.Text("Hasil pemeriksaan urutan nomor")
    state = fields.Selection([("draft", "Belum dimasukkan"), ("entered", "Sudah dimasukkan"), ("verified", "Sudah diperiksa")], string="Status", default="draft", required=True, tracking=True)

    _sql_constraints = [("unique_number", "unique(name)", "Nomor catatan sementara sudah digunakan.")]

    def action_input(self):
        self.ensure_one()
        require_role(self.env, "registration", "cashier")
        if self.reservation_id or self.sale_id:
            return {"type": "ir.actions.act_window", "name": "Transaksi hasil input", "res_model": "ss.reservation" if self.reservation_id else "ss.ticket.sale", "res_id": self.reservation_id.id or self.sale_id.id, "view_mode": "form"}
        return {"type": "ir.actions.act_window", "name": "Masukkan transaksi dari catatan", "res_model": "ss.reservation" if self.kind == "booking" else "ss.ticket.sale", "view_mode": "form", "context": {"default_kind": "booking", "default_offline_note_id": self.id}}

    def action_verify(self):
        require_role(self.env, "supervisor")
        for rec in self:
            if rec.state != "entered" or not (rec.reservation_id or rec.sale_id):
                raise UserError("Masukkan transaksi terlebih dahulu sebelum pemeriksaan.")
            if not rec.verification_notes:
                raise ValidationError("Isi hasil pencocokan nomor dengan lembar catatan manual.")
            rec.write({"state": "verified", "checker_id": self.env.uid})


class Users(models.Model):
    _inherit = "res.users"

    ss_job_title = fields.Char("Jabatan Singgasana")
    ss_role_ids = fields.Many2many(
        "res.groups",
        string="Hak akses Singgasana",
        compute="_compute_ss_roles",
        inverse="_inverse_ss_roles",
        domain=[("category_id.name", "=", "Singgasana SRC")],
        groups="base.group_system",
    )

    @api.depends("groups_id")
    def _compute_ss_roles(self):
        category = self.env.ref("singgasana_ops.category_singgasana", raise_if_not_found=False)
        for user in self:
            user.ss_role_ids = user.groups_id.filtered(lambda group: group.category_id == category)

    def _inverse_ss_roles(self):
        require_role(self.env)
        category = self.env.ref("singgasana_ops.category_singgasana")
        for user in self:
            roles = user.ss_role_ids
            if any(group.category_id != category for group in roles):
                raise ValidationError("Pilih grup jabatan Singgasana.")
            previous = user.groups_id.filtered(lambda group: group.category_id == category)
            user.groups_id = (user.groups_id - previous) | roles
