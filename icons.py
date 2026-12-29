import base64
import os

from dominate.tags import img
from dominate.util import raw

from trytond.pool import Pool

from .state import CLIENT_VERSION


ICON_ROOT = '/cassini-icons/tryton-'
SAO_ICON_PATH = os.path.abspath(os.path.join(
        os.path.dirname(__file__), '..', '..', '..', '..', 'sao', 'images'))
CUSTOM_ICONS = {
    'goblin': '/cassini-help-icons/goblin.svg',
    }


def icon(name, label=None, cls='vs-icon', icon_ids=None):
    """Return the same SVG icon asset used by Sao."""
    source = CUSTOM_ICONS.get(name)
    icon_name = 'tryton-' + name
    if source is None:
        source = ICON_ROOT + name + '.svg'
        if not os.path.isfile(os.path.join(SAO_ICON_PATH, icon_name + '.svg')):
            if icon_ids is not None:
                icon_id = icon_ids.get(icon_name) or icon_ids.get(name)
                if icon_id:
                    source = Pool().get('cassini.menu.icon').url(
                        icon_id=icon_id, v=CLIENT_VERSION)
            else:
                Icon = Pool().get('ir.ui.icon')
                icons = Icon.search([('name', '=', icon_name)], limit=1)
                if not icons and name != icon_name:
                    icons = Icon.search([('name', '=', name)], limit=1)
                    if icons:
                        cls += ' vs-custom-icon'
                if icons:
                    data = base64.b64encode(
                        icons[0].icon.encode('utf-8')).decode('ascii')
                    source = 'data:image/svg+xml;base64,' + data
    return img(
        src=source,
        alt=label or '',
        aria_hidden='false' if label else 'true',
        cls=cls)


def calendar_mode_icon(mode):
    lines = {
        'day': 'M5 10h14M5 14h14',
        'week': 'M9 6v14M15 6v14',
        'month': 'M9 6v14M15 6v14M3 11h18M3 16h18',
        }
    return raw(
        '<svg class="vs-icon" viewBox="0 0 24 24" aria-hidden="true" '
        'fill="none" stroke="currentColor" stroke-width="2">'
        '<rect x="3" y="5" width="18" height="16" rx="2"/>'
        f'<path d="M7 2v5M17 2v5{lines[mode]}"/></svg>')


def password_icon():
    return raw(
        '<svg class="vs-icon" viewBox="0 0 24 24" aria-hidden="true" '
        'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">'
        '<path d="M2 12Q12 -3 22 12Q12 27 2 12Z"/>'
        '<circle cx="12" cy="12" r="3"/>'
        '<line x1="3" y1="3" x2="21" y2="21"/></svg>')


def lock_icon(locked):
    center = 12 if locked else 9
    shackle = 'M7 10V7a5 5 0 0 1 10 0v3' if locked else 'M13 10V7a4.5 4.5 0 0 1 9 0v2'
    return raw(
        '<svg class="vs-icon" viewBox="0 0 24 24" aria-hidden="true" '
        'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">'
        f'<path d="{shackle}"/>'
        f'<rect x="{center - 7}" y="10" width="14" height="12" rx="2"/>'
        f'<path d="M{center} 15v2"/></svg>')


def fullscreen_icon(cls='vs-icon'):
    """Return the exact full-screen glyph used by the private Sao shell."""
    return raw(
        '<svg class="%s" viewBox="0 -960 960 960" '
        'aria-hidden="true" focusable="false" fill="currentColor">'
        '<path d="m 300.13115,-379.86885 1.6105,-202.67804 '
        'L 200,-480 Z m 359.33508,0.40262 L 760,-480 '
        '659.86885,-579.32591 Z M 160,-160 c -22,0 '
        '-40.83333,-7.83333 -56.5,-23.5 C 87.833333,'
        '-199.16667 80,-218 80,-240 v -480 c 0,-22 '
        '7.833333,-40.83333 23.5,-56.5 15.66667,'
        '-15.66667 34.5,-23.5 56.5,-23.5 h 640 c 22,0 '
        '40.83333,7.83333 56.5,23.5 15.66667,15.66667 '
        '23.5,34.5 23.5,56.5 v 480 c 0,22 -7.83333,'
        '40.83333 -23.5,56.5 C 840.83333,-167.83333 '
        '822,-160 800,-160 z m 0,-80 H 800 V -720 H '
        '160 Z m 0,0 v -480 z"/></svg>' % cls)


def sort_icon():
    return raw(
        '<svg class="vs-icon" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        'stroke-linejoin="round" aria-hidden="true" focusable="false">'
        '<path d="M3 5h12M3 11h8M3 17h4M18 5v15m-4-4 4 4 4-4"/></svg>')


def list_layout_icon():
    return raw(
        '<svg class="vs-icon" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        'aria-hidden="true" focusable="false">'
        '<path d="M3 5h1m4 0h13M3 12h1m4 0h13M3 19h1m4 0h13"/></svg>')


def manage_accounts_icon():
    # Google Material Design Icons, action/manage_accounts (Apache-2.0).
    return raw(
        '<svg class="vs-icon" viewBox="0 0 24 24" fill="currentColor" '
        'aria-hidden="true" focusable="false">'
        '<circle cx="10" cy="8" r="4"/>'
        '<path d="M10.67,13.02C10.45,13.01,10.23,13,10,13c-2.42,0-4.68,0.67-6.61,'
        '1.82C2.51,15.34,2,16.32,2,17.35V20h9.26 C10.47,18.87,10,17.49,10,16C10,1'
        '4.93,10.25,13.93,10.67,13.02z"/>'
        '<path d="M20.75,16c0-0.22-0.03-0.42-0.06-0.63l1.14-1.01l-1-1.73l-1.45,0.'
        '49c-0.32-0.27-0.68-0.48-1.08-0.63L18,11h-2l-0.3,1.49 c-0.4,0.15-0.76,0.3'
        '6-1.08,0.63l-1.45-0.49l-1,1.73l1.14,1.01c-0.03,0.21-0.06,0.41-0.06,0.63s'
        '0.03,0.42,0.06,0.63l-1.14,1.01 l1,1.73l1.45-0.49c0.32,0.27,0.68,0.48,1.0'
        '8,0.63L16,21h2l0.3-1.49c0.4-0.15,0.76-0.36,1.08-0.63l1.45,0.49l1-1.73l-1'
        '.14-1.01 C20.72,16.42,20.75,16.22,20.75,16z M17,18c-1.1,0-2-0.9-2-2s0.9-'
        '2,2-2s2,0.9,2,2S18.1,18,17,18z"/>'
        '</svg>')


def share_icon():
    # Google Material Design Icons, social/share (Apache-2.0).
    return raw(
        '<svg class="vs-icon" viewBox="0 0 24 24" fill="currentColor" '
        'aria-hidden="true" focusable="false">'
        '<path d="M18 16.08c-.76 0-1.44.3-1.96.77L8.91 12.7c.05-.23.09-.46.09-.7'
        's-.04-.47-.09-.7l7.05-4.11c.54.5 1.25.81 2.04.81 1.66 0 3-1.34 3-3'
        's-1.34-3-3-3-3 1.34-3 3c0 .24.04.47.09.7L8.04 9.81C7.5 9.31 6.79 9 6 9'
        'c-1.66 0-3 1.34-3 3s1.34 3 3 3c.79 0 1.5-.31 2.04-.81l7.12 4.16'
        'c-.05.21-.08.43-.08.65 0 1.61 1.31 2.92 2.92 2.92 1.61 0 2.92-1.31 '
        '2.92-2.92s-1.31-2.92-2.92-2.92z"/></svg>')


def toolbox_icon():
    return raw(
        '<svg class="vs-icon" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linejoin="round" '
        'aria-hidden="true" focusable="false">'
        '<path d="M8 7V4h8v3M2 12V9l2-2h16l2 2v3M2 12v8h20v-8H2Z"/>'
        '<path d="M7 10v5m10-5v5"/></svg>')


def filter_icon(cls='vs-icon'):
    """Return the funnel glyph used for Sao's advanced filter."""
    return raw(
        '<svg class="%s" viewBox="0 -960 960 960" '
        'aria-hidden="true" focusable="false" fill="currentColor">'
        '<path d="M440-160q-17 0-28.5-11.5T400-200v-240L168-730'
        'q-15-20-4.5-45t36.5-25h560q26 0 36.5 25t-4.5 45L560-440'
        'v240q0 17-11.5 28.5T520-160h-80Zm40-308 197-252H283'
        'l197 252v188-188Z"/></svg>' % cls)


def theme_icon(dark=False, cls='vs-icon'):
    """Render an unambiguous sun/moon icon for the current theme."""
    path = (
        'M480-120q-150 0-255-105T120-480q0-150 105-255t255-105'
        'q14 0 27.5 1t26.5 3q-41 29-65 75t-24 101q0 90 62.5 '
        '152.5T660-445q55 0 101-24t75-65q2 13 3 26.5t1 27.5'
        'q0 150-105 255T480-120Z'
        if dark else
        'M440-760v-160h80v160h-80Zm266 110-55-55 112-117 56 '
        '59-113 113Zm54 210v-80h160v80H760ZM440-40v-160h80v160'
        'h-80ZM254-650 141-763l56-56 113 113-56 56Zm508 509'
        'L650-254l56-56 113 113-57 56ZM40-440v-80h160v80H40Zm157 '
        '299-56-56 113-113 56 56L197-141Zm283-99q-100 0-170-70'
        't-70-170q0-100 70-170t170-70q100 0 170 70t70 170q0 '
        '100-70 170t-170 70Z')
    return raw(
        '<svg class="%s" viewBox="0 -960 960 960" '
        'aria-hidden="true" focusable="false" fill="currentColor">'
        '<path d="%s"/></svg>' % (cls, path))
