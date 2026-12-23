from contextlib import nullcontext
from datetime import datetime, timedelta
from hashlib import sha256
from hmac import compare_digest, digest

from trytond.modules.voyager.voyager import (
    CACHE_ENABLED, CACHE_TIMEOUT, VoyagerCache)
from trytond.pool import Pool, PoolMeta
from trytond.protocols.wrappers import remove_auth_cookies
from trytond.tools import timezone
from trytond.transaction import Transaction, check_access, without_check_access
from werkzeug.utils import redirect
from werkzeug.wrappers import Response

from .engine import CassiniEngine

WORKSPACE_COOKIE = 'cassini_workspace'
_TIMEZONES = timezone.available_timezones()
_CACHE = (
    VoyagerCache('cassini.cache', duration=CACHE_TIMEOUT)
    if CACHE_ENABLED else None)


def cassini_session_id(database, token):
    """Return an opaque Voyager session key for a Tryton session token."""
    value = '%s\0%s' % (database, token)
    return 'cassini-' + sha256(value.encode()).hexdigest()


def workspace_marker(session):
    # Keep Voyager's session key out of the marker. Rotating that key
    # after authentication also invalidates the previous marker.
    data = f'cassini-workspace:{Transaction().database.name}:{session.id}'
    signature = digest(session.session_id.encode(), data.encode(), 'sha256')
    return f'{session.id}.{signature.hex()}'


def remember_workspace(response, session):
    response.set_cookie(WORKSPACE_COOKIE, workspace_marker(session),
        path=f'/{Transaction().database.name}/cassini',
        max_age=90 * 24 * 3600, secure=True, httponly=True, samesite='Strict')


def bind_workspace(request, session, user_id, session_id):
    """Bind a fresh, authenticated Tryton login to this browser's workspace."""
    pool = Pool()
    Workspace = pool.get('cassini.workspace')
    marker = request.cookies.get(WORKSPACE_COOKIE, '')
    key, _, signature = marker.partition('.')
    if (key.isascii() and key.isdecimal() and len(key) <= 18
            and len(signature) == 64 and signature.isascii()):
        previous = Workspace.search([
                ('session', '=', int(key)),
                ('session.site', '=', session.site.id),
                ('session.system_user', '=', user_id),
                ('user', '=', user_id),
                ])
        if previous and compare_digest(
                workspace_marker(previous[0].session), marker):
            session = previous[0].session
            for workspace in previous:
                engine = CassiniEngine(workspace)
                for tab in engine.interface.tabs:
                    tab.pop('client_version', None)
                engine.save()
    session.session_id = session_id
    session.system_user = user_id
    session.expiration_date = datetime.now() + timedelta(
        seconds=session.site.session_lifetime)
    session.save()
    Workspace.get(session, pool.get('res.user')(user_id))
    return session


def cassini_user_id(request):
    """Validate Cassini authentication with Tryton's session storage."""
    cache_key = 'cassini.authenticated_user'
    if cache_key in request.environ:
        return request.environ[cache_key] or None
    authentication = request.session
    user_id = None
    if (authentication
            and Pool().get('ir.session').check(
                authentication.userid, authentication.token)):
        user_id = authentication.userid
    request.environ[cache_key] = user_id or False
    return user_id


class Session(metaclass=PoolMeta):
    __name__ = 'www.session'

    @classmethod
    def get(cls, request):
        site_id = Transaction().context.get('site')
        site = Pool().get('www.site')(site_id) if site_id else None
        if not site or site.type != 'cassini':
            return super().get(request)

        authentication = request.session
        user_id = cassini_user_id(request)
        if not user_id:
            session = super().get(request)
            # A legacy Voyager cookie must never keep Cassini authenticated
            # after the corresponding Tryton session has expired.
            if session.system_user:
                session.set_system_user(None)
            return session

        prepared_session = request.environ.get('cassini.www_session')
        if prepared_session:
            return prepared_session

        session_id = cassini_session_id(
            Transaction().database.name, authentication.token)
        sessions = cls.search([
                ('site', '=', site.id),
                ('session_id', '=', session_id),
                ], limit=1)
        if sessions:
            session, = sessions
            if (not session.system_user
                    or session.system_user.id != user_id):
                session.system_user = user_id
                session.save()
        else:
            session = cls()
            session.site = site
            session.session_id = session_id
            session.system_user = user_id
            session.expiration_date = datetime.now() + timedelta(
                seconds=site.session_lifetime)
            session.save()
        return session


class Site(metaclass=PoolMeta):
    __name__ = 'www.site'
    _cassini_routes = {}

    @classmethod
    def __setup__(cls):
        super().__setup__()
        cls.type.selection.append(('cassini', 'Cassini'))

    def get_cache(self, session, request):
        if self.type == 'cassini':
            # Cache invalidations are propagated asynchronously between
            # workers.  The first request after saving preferences must read
            # the new user context from the database instead of risking a
            # stale language, company or warehouse from another worker.
            if getattr(request, 'args', {}).get('_cassini_reload'):
                return None
            return _CACHE
        return super().get_cache(session, request)

    @classmethod
    def dispatch(cls, site_type, site_id, request, user_id=None,
            web_prefix=None):
        context = nullcontext()
        client_context = nullcontext()
        if site_type == 'cassini':
            prefix = (web_prefix or '').rstrip('/')
            authenticated_user = cassini_user_id(request)
            public_paths = {
                prefix,
                prefix + '/',
                prefix + '/login',
                prefix + '/login-request',
                }
            public = (
                request.path in public_paths
                or request.path.startswith(prefix + '/asset/')
                or request.path.startswith(prefix + '/share/')
                or request.path.startswith(prefix + '/login/share/'))
            if not public and not authenticated_user:
                login_url = prefix + '/login'
                if request.headers.get('HX-Request'):
                    response = Response(
                        '', headers={'HX-Redirect': login_url})
                else:
                    response = redirect(login_url)
                remove_auth_cookies(
                    response, Transaction().database.name)
                response.delete_cookie('session_id', path='/')
                return response
            if authenticated_user:
                if site_id:
                    site = cls(site_id)
                else:
                    sites = cls.search([
                            ('type', '=', 'cassini'),
                            ], limit=1)
                    if sites:
                        site, = sites
                    else:
                        site = cls()
                        site.name = 'cassini'
                        site.type = 'cassini'
                        site.url = request.url_root
                        site.save()
                authentication = request.session
                session_id = cassini_session_id(
                    Transaction().database.name, authentication.token)
                Session = Pool().get('www.session')
                sessions = Session.search([
                        ('site', '=', site.id),
                        ('session_id', '=', session_id),
                        ], limit=1)
                session = sessions[0] if sessions else None
                ready = (
                    session
                    and session.system_user
                    and session.system_user.id == authenticated_user)
                if not ready:
                    if not session:
                        session = Session()
                        session.site = site
                    session = bind_workspace(
                        request, session, authenticated_user, session_id)
                    shell_url = prefix + '/app'
                    if request.headers.get('HX-Request'):
                        response = Response(
                            '', headers={'HX-Redirect': shell_url})
                    else:
                        response = redirect(shell_url)
                    remember_workspace(response, session)
                    response.delete_cookie('session_id', path='/')
                    return response
                request.environ['cassini.www_session'] = session
                # Voyager switches to the session user, but unlike Tryton's
                # RPC dispatcher it does not enable ORM access checks.
                context = check_access()
                # Sao displays UTC datetimes in the browser's zone. Keep it
                # request-local, separate from Voyager's cached preferences.
                # bus.notify targets the client in the transaction context.
                # Never expose the session key as a channel name.
                window = request.environ.get('cassini.window', 'main')
                if window != 'main':
                    session_id += '/' + window
                client = digest(session_id.encode(), b'cassini-bus', 'sha256').hex()
                local = {'client': client, '_cassini_window': window}
                with Transaction().set_context(local), without_check_access():
                    workspace = Pool().get('cassini.workspace').get(
                        session, session.system_user)
                    if not workspace:
                        if request.method == 'GET':
                            return redirect(prefix + '/app')
                        return Response(status=404)
                zone = request.cookies.get('cassini_timezone')
                if zone in _TIMEZONES:
                    local['timezone'] = zone
                client_context = Transaction().set_context(**local)
            elif request.path in public_paths or request.path.startswith(
                    prefix + '/login/share/'):
                Lang = Pool().get('ir.lang')
                languages = {code.replace('_', '-').lower(): code
                    for code in Lang.get_translatable_languages()}
                language = 'en'
                for tag, quality in request.accept_languages:
                    if not quality:
                        continue
                    tag = tag.lower().replace('_', '-')
                    match = languages.get(tag) or languages.get(tag.split('-')[0])
                    if match:
                        language = match
                        break
                context = Transaction().set_context(language=language)
        with context, client_context:
            response = super().dispatch(
                site_type, site_id, request, user_id, web_prefix)
        if site_type == 'cassini' and response:
            if authenticated_user and request.path == prefix + '/app':
                # Also enrol browsers that were already signed in at upgrade.
                remember_workspace(response, session)
            # History must not revive obsolete workspace or login markup.
            # Static assets and icons retain their own caching policy.
            if response.mimetype == 'text/html':
                response.headers['Cache-Control'] = 'private, no-store'
            # Cassini authenticates with Tryton's standard persistent cookie.
            # Remove Voyager's independent browser-session cookie so it can
            # neither shadow nor outlive the authenticated Tryton session.
            response.delete_cookie('session_id', path='/')
        return response

    def _get_context(self, session, component_model, args):
        context = super()._get_context(session, component_model, args)
        if self.type == 'cassini' and session.system_user:
            with Transaction().set_user(session.system_user.id), without_check_access():
                workspace = Pool().get('cassini.workspace').get(
                    session, session.system_user)
                context.update(workspace.window_context())
        return context

    def get_site_info(self, web_prefix):
        if self.type != 'cassini':
            return super().get_site_info(web_prefix)
        key = (
            Transaction().database.name,
            self.url,
            web_prefix,
            )
        cached = self._cassini_routes.get(key)
        if cached is None:
            web_map, _adapter, endpoint_args, error_handlers = (
                super().get_site_info(web_prefix))
            cached = (web_map, endpoint_args, error_handlers)
            self._cassini_routes[key] = cached
        web_map, endpoint_args, error_handlers = cached
        return (
            web_map,
            web_map.bind(self.url, '/'),
            endpoint_args,
            error_handlers)
