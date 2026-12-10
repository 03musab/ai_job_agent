from functools import wraps
from flask import abort, flash, redirect, url_for, jsonify, request
from flask_login import current_user, login_required


def require_role(*roles: str):
    """
    Decorator to restrict route access by user role.
    Supports single role or multiple roles (e.g. 'seeker', 'job_seeker').
    """
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            user_role = current_user.role if current_user.is_authenticated else None
            normalized_roles = set()
            for r in roles:
                normalized_roles.add(r)
                if r in ('seeker', 'job_seeker'):
                    normalized_roles.update(['seeker', 'job_seeker'])

            if not current_user.is_authenticated or user_role not in normalized_roles:
                if request.path.startswith('/api/'):
                    return jsonify({'error': 'Access denied. Insufficient permissions.'}), 403
                flash('Access denied. You do not have permission to view this page.', 'danger')
                return redirect(url_for('dashboard'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator


def require_admin(f):
    """Restrict an endpoint to authenticated users named in ADMIN_USERNAMES."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or not getattr(current_user, 'is_admin', False):
            if request.path.startswith('/api/'):
                return jsonify({'error': 'Admin access required.'}), 403
            abort(403)
        return f(*args, **kwargs)
    return decorated_function


def require_company_owner(f):
    """
    Decorator for company routes that require an authenticated recruiter
    who owns the requested recruiter_id resource.
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            return jsonify({'success': False, 'message': 'Authentication required.'}), 401
        if getattr(current_user, 'role', None) != 'recruiter':
            return jsonify({'success': False, 'message': 'Recruiter role required.'}), 403
        recruiter_id = kwargs.get('recruiter_id')
        if recruiter_id is None:
            return jsonify({'success': False, 'message': 'Invalid request.'}), 400
        if recruiter_id != current_user.id:
            return jsonify({'success': False, 'message': 'Access denied. You can only manage your own company.'}), 403
        return f(*args, **kwargs)
    return decorated_function


def require_verified_company(f):
    """
    Enforce that a recruiter has created AND verified their company before
    accessing the Recruiter Dashboard, posting jobs, or managing applicants.
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            if request.path.startswith('/api/'):
                return jsonify({'success': False, 'error': 'Authentication required.'}), 401
            return redirect(url_for('login'))
        if getattr(current_user, 'role', None) != 'recruiter':
            if request.path.startswith('/api/'):
                return jsonify({'success': False, 'error': 'Recruiter role required.'}), 403
            return redirect(url_for('dashboard'))

        from app import JobDatabase
        company = JobDatabase().get_company_by_recruiter(current_user.id)
        status = (company.get('verification_status') or 'unverified') if company else 'unverified'
        if not company or status != 'verified':
            if request.path.startswith('/api/'):
                msg = (
                    'Your company verification is currently under review. '
                    'You will unlock dashboard and job posting access once approved.'
                    if status == 'pending_review'
                    else 'Please add and verify your company in onboarding before accessing this feature.'
                )
                return jsonify({
                    'success': False,
                    'error': msg,
                    'verification_status': status,
                    'redirect_url': url_for('onboarding'),
                }), 403
            if status == 'pending_review':
                flash('Your company verification is under review. Dashboard access unlocks once approved.', 'info')
            else:
                flash('Please add and verify your company to unlock the Recruiter Dashboard and job posting.', 'warning')
            return redirect(url_for('onboarding'))
        return f(*args, **kwargs)
    return decorated_function


# Alias for backward compatibility
require_recruiter_company_owner = require_company_owner
