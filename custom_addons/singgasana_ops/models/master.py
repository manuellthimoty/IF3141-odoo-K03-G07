from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


def require_role(env, *roles):
    if not env.su and not any(env.user.has_group("singgasana_ops.group_" + role) for role in ("manager",) + roles):
        raise AccessError("Jabatan Anda tidak memiliki hak untuk melakukan tindakan ini.")


class ArchiveMixin(models.AbstractModel):
    _name = "ss.archive.mixin"
    _description = "Pemulihan arsip oleh Manager Umum"

    active = fields.Boolean(default=True)

    def write(self, vals):
        if vals.get("active") and any(not rec.active for rec in self):
            require_role(self.env)
        return super().write(vals)

    def action_restore(self):
        require_role(self.env)
        self.write({"active": True})


class Customer(models.Model):
    _name = "ss.customer"
    _description = "Pelanggan Singgasana"
    _inherit = ["ss.archive.mixin", "mail.thread"]
    _order = "name"

    name = fields.Char("Nama pelanggan", required=True, tracking=True)
    phone = fields.Char("Nomor telepon", required=True, tracking=True)
    email = fields.Char("Email")
    institution = fields.Char("Institusi")
    membership_ids = fields.One2many("ss.membership", "customer_id", string="Membership")
    reservation_ids = fields.One2many("ss.reservation", "customer_id", string="Riwayat booking & acara")
    booking_count = fields.Integer("Booking 3 bulan terakhir", compute="_compute_summary")
    member_status = fields.Char("Status membership", compute="_compute_summary")
    notes = fields.Text("Catatan")

    @api.depends("reservation_ids.start", "reservation_ids.kind", "membership_ids.date_end", "membership_ids.date_start", "membership_ids.state")
    def _compute_summary(self):
        today = fields.Date.context_today(self)
        for rec in self:
            rec.booking_count = len(rec.reservation_ids.filtered(lambda r: r.kind == "booking" and r.start.date() >= today - timedelta(days=90)))
            current = rec.membership_ids.filtered(lambda m: m.state == "active" and m.date_start <= today <= m.date_end)
            rec.member_status = "Member aktif" if current else "Nonmember"

    @api.constrains("phone")
    def _check_phone(self):
        for rec in self:
            normalized = "".join(c for c in rec.phone if c.isdigit())
            if not normalized:
                raise ValidationError("Nomor telepon harus berisi angka.")
            for other in self.with_context(active_test=False).search([("id", "!=", rec.id)]):
                if "".join(c for c in other.phone if c.isdigit()) == normalized:
                    raise ValidationError("Nomor telepon sudah terdaftar pada pelanggan lain.")

    def action_history(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": "Riwayat • " + self.name, "res_model": "ss.reservation", "view_mode": "tree,form", "domain": [("customer_id", "=", self.id)], "context": {"default_customer_id": self.id}}


class Facility(models.Model):
    _name = "ss.facility"
    _description = "Fasilitas olahraga dan acara"
    _inherit = "ss.archive.mixin"
    _order = "name"

    name = fields.Char("Nama fasilitas", required=True)
    category = fields.Selection([("badminton", "Badminton"), ("tennis", "Tenis"), ("futsal", "Futsal"), ("fitness", "Fitness"), ("hall", "Ruang serbaguna")], string="Jenis fasilitas", required=True)
    capacity = fields.Integer("Kapasitas", default=4)
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.ref("base.IDR"))
    rate = fields.Monetary("Tarif per jam", required=True)
    description = fields.Text("Keterangan")

    @api.model
    def initialize_currency(self):
        require_role(self.env)
        self.env.ref("base.IDR").write({"active": True})

    @api.constrains("rate", "capacity")
    def _check_values(self):
        for rec in self:
            if rec.rate < 0 or rec.capacity <= 0:
                raise ValidationError("Tarif tidak boleh negatif dan kapasitas harus lebih dari nol.")

    def action_schedule(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id("singgasana_ops.action_schedule")
        action.update(domain=[("facility_id", "=", self.id), ("state", "in", ["confirmed", "done"])], context={"default_facility_id": self.id})
        return action


class Membership(models.Model):
    _name = "ss.membership"
    _description = "Keanggotaan pelanggan"
    _rec_name = "customer_id"

    customer_id = fields.Many2one("ss.customer", string="Pelanggan", required=True, ondelete="restrict")
    facility_id = fields.Many2one("ss.facility", string="Fasilitas", required=True, ondelete="restrict")
    date_start = fields.Date("Tanggal mulai", required=True, default=fields.Date.context_today)
    date_end = fields.Date("Tanggal berakhir", required=True)
    schedule = fields.Char("Jadwal tetap", required=True, help="Contoh: Selasa dan Kamis, 18.00–20.00")
    state = fields.Selection([("active", "Aktif"), ("expired", "Berakhir"), ("cancelled", "Dibatalkan")], string="Status", default="active", required=True)

    @api.constrains("date_start", "date_end")
    def _check_dates(self):
        for rec in self:
            if rec.date_end < rec.date_start:
                raise ValidationError("Tanggal berakhir harus sama atau setelah tanggal mulai.")


class Supplier(models.Model):
    _name = "ss.supplier"
    _description = "Supplier"
    _inherit = ["ss.archive.mixin", "mail.thread"]

    name = fields.Char("Nama supplier", required=True, tracking=True)
    contact = fields.Char("Narahubung", required=True)
    phone = fields.Char("Nomor telepon", required=True)
    email = fields.Char("Email")
    category = fields.Selection([("cafe", "Bahan cafe & katering"), ("sports", "Peralatan olahraga"), ("general", "Operasional umum")], string="Kategori", required=True)
    purchase_ids = fields.One2many("ss.purchase", "supplier_id", string="Riwayat pengadaan")
    notes = fields.Text("Catatan penawaran")

    def action_history(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": "Riwayat pengadaan • " + self.name, "res_model": "ss.purchase", "view_mode": "tree,form", "domain": [("supplier_id", "=", self.id)], "context": {"default_supplier_id": self.id}}


class Item(models.Model):
    _name = "ss.item"
    _description = "Barang pengadaan"
    _inherit = "ss.archive.mixin"

    name = fields.Char("Nama barang", required=True)
    unit = fields.Char("Satuan", default="buah", required=True)


class TicketType(models.Model):
    _name = "ss.ticket.type"
    _description = "Jenis tiket kolam"
    _inherit = "ss.archive.mixin"

    name = fields.Char("Jenis tiket", required=True)
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.ref("base.IDR"))
    price = fields.Monetary("Harga tiket", required=True)

    @api.constrains("price")
    def _check_price(self):
        if any(rec.price <= 0 for rec in self):
            raise ValidationError("Harga tiket harus lebih dari nol.")


class Lead(models.Model):
    _name = "ss.lead"
    _description = "Calon pelanggan"
    _inherit = ["ss.archive.mixin", "mail.thread"]
    _order = "followup_date, id desc"

    name = fields.Char("Nama / institusi", required=True, tracking=True)
    contact = fields.Char("Narahubung", required=True)
    phone = fields.Char("Nomor telepon", required=True)
    source = fields.Selection([("visit", "Kunjungan langsung"), ("school", "Kerja sama sekolah"), ("company", "Kerja sama perusahaan"), ("referral", "Referensi"), ("social", "Media sosial")], string="Sumber", required=True)
    owner_id = fields.Many2one("res.users", string="Penanggung jawab", default=lambda self: self.env.user, required=True)
    followup_date = fields.Date("Follow-up berikutnya", required=True, default=fields.Date.context_today)
    state = fields.Selection([("new", "Baru"), ("contacted", "Dihubungi"), ("interested", "Tertarik"), ("won", "Menjadi pelanggan"), ("lost", "Tidak dilanjutkan")], string="Tahap", default="new", required=True, tracking=True)
    followup_ids = fields.One2many("ss.followup", "lead_id", string="Riwayat follow-up")
    customer_id = fields.Many2one("ss.customer", string="Pelanggan hasil konversi", readonly=True)

    def action_convert(self):
        self.ensure_one()
        require_role(self.env, "marketing")
        if not self.customer_id:
            customer = self.env["ss.customer"].search([("phone", "=", self.phone)], limit=1)
            if not customer:
                customer = self.env["ss.customer"].create({"name": self.contact, "institution": self.name, "phone": self.phone})
            self.write({"customer_id": customer.id, "state": "won"})
        return {"type": "ir.actions.act_window", "res_model": "ss.customer", "res_id": self.customer_id.id, "view_mode": "form", "name": "Pelanggan"}


class Followup(models.Model):
    _name = "ss.followup"
    _description = "Tindak lanjut calon pelanggan"
    _order = "date desc, id desc"

    lead_id = fields.Many2one("ss.lead", required=True, ondelete="cascade")
    date = fields.Date("Tanggal", required=True, default=fields.Date.context_today)
    user_id = fields.Many2one("res.users", string="Petugas", required=True, default=lambda self: self.env.user)
    result = fields.Text("Hasil komunikasi", required=True)
