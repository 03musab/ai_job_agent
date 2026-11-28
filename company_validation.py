import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit


CURRENT_YEAR = 2026
MIN_FOUNDED_YEAR = 1800
COMPANY_NAME_MIN_LEN = 2
COMPANY_NAME_MAX_LEN = 100
DESCRIPTION_MAX_LEN = 500
MAX_VERIFICATION_DOC_SIZE = 5 * 1024 * 1024  # 5 MB
ALLOWED_VERIFICATION_DOC_EXTENSIONS = {'pdf', 'png', 'jpg', 'jpeg'}

FREE_EMAIL_DOMAINS = {
    'gmail.com', 'googlemail.com', 'yahoo.com', 'yahoo.co.in', 'yahoo.co.uk',
    'outlook.com', 'hotmail.com', 'live.com', 'msn.com', 'icloud.com',
    'me.com', 'mac.com', 'proton.me', 'protonmail.com', 'aol.com',
    'zoho.com', 'yandex.com', 'yandex.ru', 'mail.com', 'gmx.com',
    'gmx.net', 'rediffmail.com', 'fastmail.com', 'tutanota.com', 'pm.me',
}

DISPOSABLE_EMAIL_DOMAINS = {
    'mailinator.com', 'guerrillamail.com', 'guerrillamail.net', 'tempmail.com',
    'temp-mail.org', '10minutemail.com', 'yopmail.com', 'throwawaymail.com',
    'trashmail.com', 'sharklasers.com', 'getnada.com', 'dispostable.com',
    'maildrop.cc', 'fakeinbox.com', 'mohmal.com', 'burnermail.io',
}

URL_PATTERN = re.compile(
    r'^https?://'
    r'(?:(?:[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?\.)+[A-Z]{2,24}\.?|'
    r'localhost|'
    r'\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})'
    r'(?::\d+)?'
    r'(?:/?|[/?]\S+)$',
    re.IGNORECASE,
)

EMAIL_PATTERN = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
IPV4_PATTERN = re.compile(r'^\d{1,3}(?:\.\d{1,3}){3}$')


def _strip_www(host: str) -> str:
    h = (host or '').strip().lower().rstrip('.')
    if h.startswith('www.'):
        h = h[4:]
    return h


def extract_domain_from_url(website: str) -> str:
    """Return normalized hostname (without scheme, port, or leading www.) from a URL."""
    raw = (website or '').strip()
    if not raw:
        return ''
    if not re.match(r'^https?://', raw, re.IGNORECASE):
        raw = 'https://' + raw
    parsed = urlsplit(raw)
    host = (parsed.hostname or '').strip().lower().rstrip('.')
    return _strip_www(host)


def extract_domain_from_email(email: str) -> str:
    """Return normalized domain part of an email address."""
    raw = (email or '').strip().lower()
    if '@' not in raw or not EMAIL_PATTERN.match(raw):
        return ''
    return _strip_www(raw.rsplit('@', 1)[1])


def _is_blocked_host(domain: str) -> bool:
    if not domain or '.' not in domain:
        return True
    if domain in ('localhost', '127.0.0.1', '0.0.0.0') or IPV4_PATTERN.match(domain):
        return True
    # Block punycode / IDN homograph tricks
    if any(part.startswith('xn--') for part in domain.split('.')):
        return True
    return False


def domains_match(email_domain: str, website_domain: str) -> bool:
    """Check whether work email domain matches website domain (exact or subdomain)."""
    ed = _strip_www(email_domain)
    wd = _strip_www(website_domain)
    if not ed or not wd:
        return False
    return ed == wd or ed.endswith('.' + wd) or wd.endswith('.' + ed)


def validate_work_email_for_company(work_email: str, website: str) -> Tuple[bool, str, str]:
    """
    Validate that work_email is a corporate email matching the company website domain.
    Returns (is_valid, verified_domain, error_message).
    """
    email_clean = (work_email or '').strip().lower()
    website_clean = (website or '').strip()
    if not website_clean:
        return False, '', 'Official company website URL is required for domain verification.'
    if not is_valid_url(website_clean):
        return False, '', 'Website must be a valid URL starting with http:// or https://.'
    if not email_clean or not EMAIL_PATTERN.match(email_clean):
        return False, '', 'Please enter a valid corporate work email address.'

    email_domain = extract_domain_from_email(email_clean)
    website_domain = extract_domain_from_url(website_clean)

    if _is_blocked_host(website_domain) or _is_blocked_host(email_domain):
        return False, '', 'Please use a valid public company domain (IP addresses and localhost are not allowed).'

    if email_domain in FREE_EMAIL_DOMAINS or email_domain in DISPOSABLE_EMAIL_DOMAINS:
        return (
            False,
            '',
            f'Personal or disposable email domains ({email_domain}) cannot be used for instant verification. '
            'Use your corporate work email or upload a business registration document instead.',
        )

    if not domains_match(email_domain, website_domain):
        return (
            False,
            '',
            f'Work email domain (@{email_domain}) must match your company website domain ({website_domain}).',
        )

    return True, website_domain, ''


def check_domain_has_mx(domain: str) -> bool:
    """Best-effort DNS MX check via dnspython. Returns True if MX exists or dnspython is unavailable."""
    clean = _strip_www(domain)
    if not clean:
        return False
    try:
        import dns.resolver  # type: ignore
    except ImportError:
        return True
    try:
        answers = dns.resolver.resolve(clean, 'MX', lifetime=4.0)
        return len(list(answers)) > 0
    except Exception:
        return False


DANGEROUS_PDF_TOKENS = (
    b'/JavaScript',
    b'/JS',
    b'/Launch',
    b'/OpenAction',
    b'/AA',
    b'/EmbeddedFile',
    b'/RichMedia',
    b'/XFA',
    b'/SubmitForm',
    b'/ImportData',
)


def _scan_pdf_bytes_for_threats(raw: bytes) -> Tuple[bool, str]:
    """Reject PDFs containing embedded scripts, launch actions, or malformed structures."""
    for token in DANGEROUS_PDF_TOKENS:
        if re.search(re.escape(token) + rb'(?![A-Za-z0-9])', raw):
            return (
                False,
                f'Security check failed: PDF contains disallowed active content ({token.decode("ascii", "ignore")}). '
                'Please upload a flat/printed PDF or PNG/JPG image.',
            )
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(stream=raw, filetype='pdf')
        try:
            if doc.is_encrypted:
                return False, 'Password-protected or encrypted PDFs are not allowed.'
            if doc.page_count < 1 or doc.page_count > 25:
                return False, 'PDF must contain between 1 and 25 pages.'
        finally:
            doc.close()
    except ImportError:
        pass
    except Exception:
        return False, 'Could not safely parse this PDF. Please upload a valid, non-corrupted PDF or image.'
    return True, ''


def _check_virustotal_hash(sha256_hex: str) -> Tuple[bool, str]:
    """Optional VirusTotal hash reputation check when VIRUSTOTAL_API_KEY is set."""
    import os
    vt_key = (os.environ.get('VIRUSTOTAL_API_KEY') or '').strip()
    if not vt_key:
        return True, ''
    try:
        import requests
        resp = requests.get(
            f'https://www.virustotal.com/api/v3/files/{sha256_hex}',
            headers={'x-apikey': vt_key},
            timeout=6,
        )
        if resp.status_code == 200:
            stats = (resp.json().get('data') or {}).get('attributes', {}).get('last_analysis_stats', {})
            if int(stats.get('malicious') or 0) > 0 or int(stats.get('suspicious') or 0) > 0:
                return False, 'Security scan flagged this file as potentially malicious.'
    except Exception:
        pass
    return True, ''


def compute_file_sha256(file_path: str) -> str:
    """Return hex SHA-256 digest of a file on disk."""
    import hashlib
    h = hashlib.sha256()
    with open(file_path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def render_safe_doc_preview_png(file_path: str, page: int = 0) -> Tuple[bytes, int]:
    """
    Content Disarm & Reconstruction (CDR): render a PDF page or uploaded image
    into a flat, inert PNG so admins can inspect documents without executing raw files.
    Returns (png_bytes, total_pages).
    """
    import fitz  # PyMuPDF
    ext = file_path.rsplit('.', 1)[-1].lower() if '.' in file_path else ''
    if ext == 'pdf':
        doc = fitz.open(file_path)
        try:
            total = max(1, doc.page_count)
            idx = max(0, min(int(page or 0), total - 1))
            pix = doc[idx].get_pixmap(dpi=144, alpha=False)
            return pix.tobytes('png'), total
        finally:
            doc.close()
    # Re-render PNG/JPG through PyMuPDF Pixmap to strip all EXIF/comments/trailing polyglot bytes
    pix = fitz.Pixmap(file_path)
    if pix.n - pix.alpha > 3:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    return pix.tobytes('png'), 1


def validate_verification_document(file_storage) -> Tuple[bool, str, str]:
    """
    Validate an uploaded company verification document:
    - extension allowlist (PDF, PNG, JPG, JPEG)
    - size <= 5 MB
    - magic bytes check
    - PDF active-content / script / launch-action scan + PyMuPDF parse check
    - image script/polyglot marker check
    - optional VirusTotal SHA-256 check if VIRUSTOTAL_API_KEY is configured
    Returns (is_valid, extension, error_message).
    """
    import hashlib
    if not file_storage or not getattr(file_storage, 'filename', ''):
        return False, '', 'Please choose a business verification document (PDF, PNG, or JPG).'

    filename = str(file_storage.filename)
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    if ext not in ALLOWED_VERIFICATION_DOC_EXTENSIONS:
        return False, '', 'Invalid file type. Allowed formats: PDF, PNG, JPG, JPEG.'

    stream = getattr(file_storage, 'stream', file_storage)
    try:
        pos = stream.tell()
    except Exception:
        pos = 0

    try:
        raw = stream.read(MAX_VERIFICATION_DOC_SIZE + 1)
        stream.seek(pos)
    except Exception:
        return False, '', 'Could not read the uploaded file. Please try again.'

    size = len(raw)
    if size <= 0:
        return False, '', 'Uploaded file is empty.'
    if size > MAX_VERIFICATION_DOC_SIZE:
        return False, '', 'Verification document must be under 5 MB.'

    head = raw[:16]
    # Magic bytes validation
    if ext == 'pdf' and not head.startswith(b'%PDF-'):
        return False, '', 'File does not appear to be a valid PDF document.'
    if ext == 'png' and not head.startswith(b'\x89PNG\r\n\x1a\n'):
        return False, '', 'File does not appear to be a valid PNG image.'
    if ext in ('jpg', 'jpeg') and not head.startswith(b'\xff\xd8\xff'):
        return False, '', 'File does not appear to be a valid JPEG image.'

    if ext == 'pdf':
        ok_pdf, pdf_err = _scan_pdf_bytes_for_threats(raw)
        if not ok_pdf:
            return False, '', pdf_err
    else:
        lower_raw = raw.lower()
        for bad_marker in (b'<script', b'<?php', b'javascript:'):
            if bad_marker in lower_raw:
                return False, '', 'Security check failed: image contains disallowed embedded script content.'

    sha256_hex = hashlib.sha256(raw).hexdigest()
    ok_vt, vt_err = _check_virustotal_hash(sha256_hex)
    if not ok_vt:
        return False, '', vt_err

    return True, ext, ''


def validate_company(data: Dict, require_website: bool = False) -> List[str]:
    errors: List[str] = []

    company_name = (data.get('company_name') or '').strip()
    if not company_name:
        errors.append('Company name is required.')
    elif not (COMPANY_NAME_MIN_LEN <= len(company_name) <= COMPANY_NAME_MAX_LEN):
        errors.append(f'Company name must be between {COMPANY_NAME_MIN_LEN} and {COMPANY_NAME_MAX_LEN} characters.')

    description = (data.get('description') or '').strip()
    if description and len(description) > DESCRIPTION_MAX_LEN:
        errors.append(f'Description must be at most {DESCRIPTION_MAX_LEN} characters.')

    website = (data.get('website') or '').strip()
    if require_website and not website:
        errors.append('Company website URL is required.')
    elif website and not URL_PATTERN.match(website):
        errors.append('Website must be a valid URL starting with http:// or https://.')

    linkedin = (data.get('linkedin') or '').strip()
    if linkedin and not URL_PATTERN.match(linkedin):
        errors.append('LinkedIn must be a valid URL starting with http:// or https://.')

    founded = data.get('founded')
    if founded is not None and founded != '':
        try:
            founded_int = int(founded)
        except (ValueError, TypeError):
            errors.append('Founded must be a valid year (integer).')
            founded_int = None
        if founded_int is not None and not (MIN_FOUNDED_YEAR <= founded_int <= CURRENT_YEAR):
            errors.append(f'Founded year must be between {MIN_FOUNDED_YEAR} and {CURRENT_YEAR}.')

    return errors


def is_valid_url(url: str) -> bool:
    if not url:
        return True
    return bool(URL_PATTERN.match(url.strip()))


def sanitize_company_data(data: Dict) -> Dict:
    result = {}
    for key in ('company_name', 'logo', 'website', 'description',
                'industry', 'company_size', 'headquarters', 'linkedin'):
        result[key] = (data.get(key) or '').strip()

    founded = data.get('founded')
    if founded is not None and founded != '':
        try:
            result['founded'] = int(founded)
        except (ValueError, TypeError):
            result['founded'] = None
    else:
        result['founded'] = None

    return result
