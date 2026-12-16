from trytond.ir.avatar import AvatarValidationError
from trytond.model import avatar_mixin
from trytond.pool import PoolMeta


class Company(avatar_mixin(100), metaclass=PoolMeta):
    __name__ = 'company.company'

    @classmethod
    def __register__(cls, module_name):
        super().__register__(module_name)
        cls.generate_avatar(cls.search([('avatars', '=', None)]))

    @classmethod
    def on_modification(cls, mode, records, field_names=None):
        super().on_modification(mode, records, field_names=field_names)
        if mode == 'create' or (mode == 'write' and 'logo' in (field_names or ())):
            cls.generate_avatar(records, refresh=mode == 'write')

    @classmethod
    def generate_avatar(cls, records, field='rec_name', *, refresh=False):
        fallback = []
        for record in records:
            if not refresh and record.has_avatar:
                continue
            logo = getattr(record, 'logo', None)
            if logo:
                try:
                    cls._set_avatar([record], 'avatar', logo)
                    continue
                except (AvatarValidationError, OSError):
                    pass
            if refresh and record.has_avatar:
                cls._set_avatar([record], 'avatar', None)
            fallback.append(record)
        super().generate_avatar(fallback, field=field)
