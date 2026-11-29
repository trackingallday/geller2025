"""File name parsing and name normalization for the competitor import.

This module is pure Python. It does not import Django. The manifest
builder, the upload script and the tests use it.

The competitor files have names of this shape:

    <Brand> - [<KIND> - ]<Product>[ - V<n>][ - <date>].<ext>

The kind token is optional ("SDS", "PI", "Info"). The date is YYYY-MM-DD
or YYYY-MM. The product part can contain " - " itself.
"""

import os
import re
import unicodedata

# The folder name gives the kind of a file.
FOLDER_KINDS = {
    'sds': 'sds',
    'pi': 'pi',
    'info sheets': 'pi',
    'images': 'image',
}

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.avif', '.gif'}

KIND_TOKENS = {'sds', 'pi', 'info', 'tds'}

DATE_RE = re.compile(r'^(\d{4}-\d{2}(-\d{2})?|undated)$', re.IGNORECASE)
VERSION_RE = re.compile(r'^v\d+(\.\d+)*$', re.IGNORECASE)

# A pack size at the end or at the start of a product name,
# for example "Floor Cleaner 5L", "Hand Soap 500 ml", "5L Oven Cleaner".
_SIZE = r'\d+(?:\.\d+)?\s?(?:ml|l|lt|ltr|litre|litres|kg|g|gm)'
TRAILING_SIZE_RE = re.compile(r'[\s\-x]*\b' + _SIZE + r'\s*$', re.IGNORECASE)
LEADING_SIZE_RE = re.compile(r'^\s*' + _SIZE + r'\b[\s\-]*', re.IGNORECASE)


def norm(text):
    """Return the text in lowercase with letters and digits only."""
    if text is None:
        return ''
    folded = unicodedata.normalize('NFKD', str(text))
    folded = folded.encode('ascii', 'ignore').decode('ascii')
    return re.sub(r'[^a-z0-9]', '', folded.lower())


def strip_size(name):
    """Return the name without a leading or trailing pack size."""
    if not name:
        return ''
    out = TRAILING_SIZE_RE.sub('', name)
    out = LEADING_SIZE_RE.sub('', out)
    return out.strip() or name


def parse_file_name(file_name, folder_brand=None):
    """Parse a competitor file name.

    Returns a dict with the keys brand, kind_token, product, version and
    date. A missing part is ''. If folder_brand is given and the file name
    does not start with it, brand is the first part only when the name
    has more than one part.
    """
    stem, _ext = os.path.splitext(file_name)
    parts = [p.strip() for p in stem.split(' - ')]
    parts = [p for p in parts if p]

    result = {'brand': '', 'kind_token': '', 'product': '',
              'version': '', 'date': ''}

    # Remove the date and the version from the end, in any order.
    changed = True
    while changed and len(parts) > 1:
        changed = False
        if DATE_RE.match(parts[-1]) and not result['date']:
            result['date'] = parts.pop()
            changed = True
        elif VERSION_RE.match(parts[-1]) and not result['version']:
            result['version'] = parts.pop().upper()
            changed = True

    if len(parts) > 1:
        result['brand'] = parts.pop(0)
    elif folder_brand and norm(parts[0]).startswith(norm(folder_brand)):
        # A name such as "XT88 Multi Purpose Cleaner" with no separator.
        result['brand'] = folder_brand

    if len(parts) > 1 and parts[0].lower() in KIND_TOKENS:
        result['kind_token'] = parts.pop(0).upper()

    result['product'] = ' - '.join(parts)
    return result


def kind_for(folder_name, file_name):
    """Return 'sds', 'pi' or 'image' for a file, or None to skip it."""
    kind = FOLDER_KINDS.get(folder_name.strip().lower())
    ext = os.path.splitext(file_name)[1].lower()
    if kind == 'image' and ext not in IMAGE_EXTENSIONS:
        return None
    if kind in ('sds', 'pi') and ext != '.pdf':
        return None
    if kind is None and folder_name == '':
        # A file directly in a brand folder ("Other Brands").
        if ext in IMAGE_EXTENSIONS:
            return 'image'
        if ext == '.pdf':
            return 'sds'
    return kind
