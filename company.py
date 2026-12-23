from urllib.parse import urljoin

from trytond.cache import Cache
from trytond.ir.avatar import AvatarValidationError
from trytond.model import avatar_mixin, fields
from trytond.pool import PoolMeta
from trytond.transaction import Transaction


class Company(avatar_mixin(100), metaclass=PoolMeta):
    __name__ = 'company.company'

    custom_avatar = fields.Boolean('Custom Avatar', readonly=True)

    _menu_cache = Cache('cassini.company.menu', duration=60,
        context_ignored_keys={'voyager_context', 'path'})

    @classmethod
    def __register__(cls, module_name):
        super().__register__(module_name)
        cls.generate_avatar(cls.search([('avatars', '=', None)]))

    @classmethod
    def preprocess_values(cls, mode, values):
        values = super().preprocess_values(mode, values)
        # Automatic images go through _set_avatar directly.
        if 'avatar' in values or mode == 'create':
            values['custom_avatar'] = bool(values.get('avatar'))
        return values

    @classmethod
    def on_modification(cls, mode, records, field_names=None):
        super().on_modification(mode, records, field_names=field_names)
        cls._menu_cache.clear()
        if mode == 'create' or (mode == 'write'
                and {'logo', 'avatar'}.intersection(field_names or ())):
            cls.generate_avatar(records, refresh=mode == 'write')

    @classmethod
    def generate_avatar(cls, records, field='rec_name', *, refresh=False):
        fallback = []
        for record in records:
            if record.custom_avatar or (not refresh and record.has_avatar):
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

    @classmethod
    def _menu_entries(cls, companies):
        # Only cache presentation data. The caller reads the user's allowed
        # companies on every request. Related party names can change separately.
        key = (Transaction().user, tuple(c.id for c in companies))
        entries = cls._menu_cache.get(key)
        if entries is not None:
            return entries
        entries = []
        for company in companies:
            # party_avatar can point company.avatar_url at the party.
            image = company.avatars[0] if company.avatars else None
            url = image.url if image else None
            if url:
                url = urljoin('/', url) + '?s=64'
                if image.write_date:
                    url += '&v=' + image.write_date.strftime('%Y%m%d%H%M%S%f')
            entries.append((company.id, company.rec_name, url))
        entries.sort(key=lambda row: row[1].casefold())
        return cls._menu_cache.set(key, tuple(entries))


class User(metaclass=PoolMeta):
    __name__ = 'res.user'

    @classmethod
    def cassini_context_relations(cls):
        # Other modules add e.g. warehouse or shop to the user context.
        return {name for name in cls._context_fields
            if name not in {'language', 'company', 'employee'}
            and name not in cls._forbidden_fields
            and cls._fields[name]._type == 'many2one'}

    @classmethod
    def get_employees(cls):
        tx = Transaction()
        context = tx.context
        if (context.get('_cassini_user') == tx.user
                and hasattr(context.get('voyager_context'), 'request')):
            user = cls(tx.user)
            if context.get('company_filter') == 'all':
                return tuple(e.id for e in user.employees)
            employee = user.employee
            return (employee.id,) if employee else ()
        return super().get_employees()
