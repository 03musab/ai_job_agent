import unittest
import os
import sys
import shutil
from unittest.mock import MagicMock, patch
from datetime import datetime

# Add parent directory to path at the beginning to verify local imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Import app standardly - assume dependencies are present in venv
from app import app, JobDatabase, Job, User
from extensions import db as extension_db
from werkzeug.security import generate_password_hash

class TestJobDatabase(JobDatabase):
    """Subclass to force using test DB."""
    def __init__(self, db_path="test_jobs.db"):
        super().__init__(db_path)

class AIJobAgentTestCase(unittest.TestCase):
    def setUp(self):
        """Set up test environment."""
        self.test_db_path = 'test_jobs.db'
        if os.path.exists(self.test_db_path):
            os.remove(self.test_db_path)
            
        # Patch JobDatabase in app to use our TestJobDatabase (fixed db path)
        self.db_patcher = patch('app.JobDatabase', side_effect=TestJobDatabase)
        self.db_patcher.start()
        
        # Configure App
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        app.config['SECRET_KEY'] = 'test-secret-key'
        
        self.client = app.test_client()
        self.app_context = app.app_context()
        self.app_context.push()
        
        # Initialize Test DB (schema)
        # Verify we are using the test db
        db = TestJobDatabase()
        db.init_db()

    def tearDown(self):
        """Clean up."""
        self.db_patcher.stop()
        self.app_context.pop()
        if os.path.exists(self.test_db_path):
            try:
                os.remove(self.test_db_path)
            except:
                pass

    def test_register_and_login_flow(self):
        """Test full register -> login -> dashboard flow."""
        # 1. Register
        with patch('app._send_email_verification_email') as send_verification:
            resp = self.client.post('/register', data={
                'username': 'tester',
                'password': 'Password123',
                'email': 'tester@example.com',
                'confirm_password': 'Password123'
            })
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b'Check your email', resp.data)

            pending_user = User.get_by_username('tester')
            self.assertEqual(pending_user.account_status, 'pending')
            first_token = send_verification.call_args.args[1]
            pending_login = self.client.post('/login', data={
                'username': 'tester',
                'password': 'Password123',
            })
            self.assertEqual(pending_login.status_code, 200)
            self.assertIn(b'Check your email', pending_login.data)
            verification_token = send_verification.call_args.args[1]
            self.assertNotEqual(first_token, verification_token)
            self.assertIn(
                b'already used',
                self.client.get(f'/confirm-email/{first_token}').data,
            )
            verified = self.client.get(f'/confirm-email/{verification_token}')
            self.assertEqual(verified.status_code, 200)
            self.assertIn(b'Your account is ready', verified.data)
            self.assertEqual(User.get_by_username('tester').account_status, 'active')

        # 2. First login after confirming the email directs to the 5-step onboarding wizard.
        resp_login = self.client.post('/login', data={
            'username': 'tester',
            'password': 'Password123'
        }, follow_redirects=True)
        self.assertIn(b'Step 1 of 5', resp_login.data)
        self.assertIn(b'How will you use AI JobSnap?', resp_login.data)

        # 3. Complete the 4-step onboarding as a Job Seeker and land on the dashboard.
        complete = self.client.post('/api/onboarding/complete', json={
            'role': 'seeker',
            'full_name': 'Tester Candidate',
            'target_role': 'Full Stack Engineer',
        })
        self.assertEqual(complete.status_code, 200)
        self.assertEqual(complete.get_json()['redirect_url'], '/dashboard?tour=1')
        dash = self.client.get('/dashboard?tour=1')
        self.assertEqual(dash.status_code, 200)
        self.assertTrue(b'Dashboard' in dash.data or b'Job Application Dashboard' in dash.data or b'Job Matches' in dash.data)
        self.assertIn(b'spotlightTourOverlay', dash.data)
        self.assertIn(b'data-auto-start="true"', dash.data)
        dismiss = self.client.post('/api/onboarding/tour-dismiss')
        self.assertEqual(dismiss.status_code, 200)

    def test_first_email_login_creates_account_and_requires_confirmation(self):
        with patch('app._send_email_verification_email') as send_verification:
            response = self.client.post('/login', data={
                'username': 'first.timer@example.com',
                'password': 'password123',
            })
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'Check your email', response.data)

            user = User.get_by_email('first.timer@example.com')
            self.assertIsNotNone(user)
            self.assertEqual(user.role, 'seeker')
            self.assertEqual(user.account_status, 'pending')
            self.assertFalse(user.onboarding_completed)

            confirmation_token = send_verification.call_args.args[1]
            verified = self.client.get(f'/confirm-email/{confirmation_token}')
            self.assertEqual(verified.status_code, 200)
            self.assertEqual(User.get_by_email('first.timer@example.com').account_status, 'active')

        signed_in = self.client.post('/login', data={
            'username': 'first.timer@example.com',
            'password': 'password123',
        }, follow_redirects=True)
        self.assertIn(b'Step 1 of 5', signed_in.data)

    def test_google_auth_creates_verified_user_and_signs_in(self):
        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {
            'GOOGLE_CLIENT_ID': 'test-client-id',
            'GOOGLE_CLIENT_SECRET': 'test-client-secret',
        }), patch('app._google_oauth_flow', return_value=flow), patch(
            'app.id_token.verify_oauth2_token',
            return_value={'email': 'new.user@example.com', 'email_verified': True},
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'expected-state'
                browser_session['google_oauth_mode'] = 'register'
                browser_session['google_oauth_role'] = 'recruiter'

            response = self.client.get(
                '/auth/google/callback?state=expected-state&code=test-code'
            )

        self.assertEqual(response.status_code, 302)
        # New recruiters must complete company verification in onboarding before accessing /recruiter
        self.assertIn('/onboarding', response.headers['Location'])
        created_user = User.get_by_email('new.user@example.com')
        self.assertIsNotNone(created_user)
        self.assertEqual(created_user.role, 'recruiter')
        self.assertEqual(created_user.account_status, 'active')

    def test_google_signin_activates_pending_beta_user_after_password_setup(self):
        database = TestJobDatabase()
        database.add_user(
            'beta_user',
            'temporary-password-hash',
            email='beta@example.com',
            is_pro=True,
            account_status='pending',
        )
        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'

        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={'email': 'beta@example.com', 'email_verified': True},
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'first-google-state'
                browser_session['google_oauth_mode'] = 'login'

            first_signin = self.client.get(
                '/auth/google/callback?state=first-google-state&code=test-code'
            )
            self.assertEqual(first_signin.status_code, 302)
            self.assertIn('/set-password/', first_signin.headers['Location'])

            password_setup = self.client.post(first_signin.headers['Location'], data={
                'password': 'a-long-and-safe-password',
                'confirm_password': 'a-long-and-safe-password',
            })
            self.assertEqual(password_setup.status_code, 302)
            activated_user = User.get_by_email('beta@example.com')
            self.assertEqual(activated_user.account_status, 'active')
            self.assertTrue(activated_user.is_pro)
            self.assertNotEqual(activated_user.password_hash, 'temporary-password-hash')

            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'second-google-state'
                browser_session['google_oauth_mode'] = 'login'

            later_signin = self.client.get(
                '/auth/google/callback?state=second-google-state&code=test-code'
            )

        self.assertEqual(later_signin.status_code, 302)
        self.assertIn('/dashboard', later_signin.headers['Location'])

    def test_google_signup_starts_oauth_with_selected_role(self):
        with patch.dict(os.environ, {
            'GOOGLE_CLIENT_ID': 'test-client-id',
            'GOOGLE_CLIENT_SECRET': 'test-client-secret',
            'GOOGLE_OAUTH_REDIRECT_URI': 'https://jobsnap.test/auth/google/callback',
        }):
            response = self.client.get('/auth/google?mode=register&role=recruiter')

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].startswith('https://accounts.google.com/'))
        self.assertIn('userinfo.email', response.headers['Location'])
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session['google_oauth_mode'], 'register')
            self.assertEqual(browser_session['google_oauth_role'], 'recruiter')
            self.assertTrue(browser_session['google_oauth_state'])

    def test_google_oauth_scope_warning_does_not_return_500(self):
        flow = MagicMock()
        flow.fetch_token.side_effect = Warning('OAuth scope changed')
        with patch('app._google_oauth_flow', return_value=flow):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'expected-state'
                browser_session['google_oauth_mode'] = 'register'

            response = self.client.get(
                '/auth/google/callback?state=expected-state&code=test-code'
            )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/login#register'))

    def test_google_auth_rejects_mismatched_state(self):
        with self.client.session_transaction() as browser_session:
            browser_session['google_oauth_state'] = 'expected-state'

        response = self.client.get('/auth/google/callback?state=wrong-state&code=test-code')

        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])
        self.assertIsNone(User.get_by_email('new.user@example.com'))

    def test_google_signin_creates_unknown_account(self):
        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={'email': 'unknown@example.com', 'email_verified': True},
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'expected-state'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = 'recruiter'

            response = self.client.get(
                '/auth/google/callback?state=expected-state&code=test-code'
            )

        self.assertEqual(response.status_code, 302)
        self.assertIn('/onboarding', response.headers['Location'])
        created_user = User.get_by_email('unknown@example.com')
        self.assertIsNotNone(created_user)
        self.assertEqual(created_user.role, 'recruiter')
        self.assertEqual(created_user.account_status, 'active')

    def test_google_signin_starts_oauth_with_selected_role(self):
        with patch.dict(os.environ, {
            'GOOGLE_CLIENT_ID': 'test-client-id',
            'GOOGLE_CLIENT_SECRET': 'test-client-secret',
            'GOOGLE_OAUTH_REDIRECT_URI': 'https://jobsnap.test/auth/google/callback',
        }):
            page = self.client.get('/login')
            self.assertNotIn(b'id="googleLoginRole"', page.data)
            self.assertNotIn(b'id="googleRoleMenu"', page.data)
            self.assertNotIn(b'id="signupRoleMenu"', page.data)
            self.assertIn(b'id="googleLoginLink"', page.data)
            self.assertIn(b'id="googleSignupLink"', page.data)
            self.assertNotIn(b'Administrator sign in', page.data)
            response = self.client.get('/auth/google?mode=login')

        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session['google_oauth_mode'], 'login')
            self.assertIsNone(browser_session['google_oauth_role'])

    def test_first_time_google_user_completes_four_step_onboarding_as_recruiter(self):
        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={'email': 'new.recruiter@example.com', 'email_verified': True},
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'expected-state'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = None

            response = self.client.get(
                '/auth/google/callback?state=expected-state&code=test-code'
            )

        self.assertEqual(response.status_code, 302)
        self.assertIn('/onboarding', response.headers['Location'])
        created_user = User.get_by_email('new.recruiter@example.com')
        self.assertIsNotNone(created_user)
        self.assertFalse(created_user.onboarding_completed)

        # Unverified recruiter cannot complete onboarding yet
        blocked = self.client.post('/api/onboarding/complete', json={
            'role': 'recruiter',
            'company_name': 'Apex Hiring AI',
            'industry': 'Artificial Intelligence',
            'website': 'https://apexhiring.ai',
        })
        self.assertEqual(blocked.status_code, 403)

        # Once company is verified, onboarding completes and unlocks recruiter dashboard
        TestJobDatabase().update_company_verification(
            created_user.id, status='verified', method='work_email_otp', verified_domain='apexhiring.ai'
        )
        complete = self.client.post('/api/onboarding/complete', json={
            'role': 'recruiter',
            'company_name': 'Apex Hiring AI',
            'industry': 'Artificial Intelligence',
            'website': 'https://apexhiring.ai',
        })
        self.assertEqual(complete.status_code, 200)
        self.assertEqual(complete.get_json()['redirect_url'], '/recruiter/dashboard?tour=1')

        rec_dash = self.client.get('/recruiter/dashboard?tour=1')
        self.assertEqual(rec_dash.status_code, 200)
        self.assertIn(b'spotlightTourOverlay', rec_dash.data)
        self.assertIn(b'data-auto-start="true"', rec_dash.data)

        updated_user = User.get_by_email('new.recruiter@example.com')
        self.assertEqual(updated_user.role, 'recruiter')
        self.assertTrue(updated_user.onboarding_completed)

    def test_google_signin_updates_existing_seeker_to_recruiter_when_recruiter_selected(self):
        database = TestJobDatabase()
        database.add_user(
            'existing_candidate',
            'temporary-hash',
            role='seeker',
            email='existing.candidate@example.com',
            account_status='active',
        )
        existing_user = User.get_by_email('existing.candidate@example.com')
        self.assertIsNotNone(existing_user)
        self.assertEqual(existing_user.role, 'seeker')

        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={'email': 'existing.candidate@example.com', 'email_verified': True},
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'expected-state'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = 'recruiter'

            response = self.client.get(
                '/auth/google/callback?state=expected-state&code=test-code'
            )

        self.assertEqual(response.status_code, 302)
        self.assertIn('/onboarding', response.headers['Location'])
        refreshed_user = User.get_by_email('existing.candidate@example.com')
        self.assertIsNotNone(refreshed_user)
        self.assertEqual(refreshed_user.role, 'recruiter')

    def test_google_signin_preserves_existing_user_role_when_role_not_selected(self):
        database = TestJobDatabase()
        rec_id = database.add_user(
            'existing_recruiter',
            'temporary-hash',
            role='recruiter',
            email='existing.recruiter@example.com',
            account_status='active',
        )
        database.save_company(rec_id, {'company_name': 'Existing Co', 'website': 'https://existing.co', 'industry': 'Tech'})
        database.update_company_verification(rec_id, status='verified', method='work_email_otp', verified_domain='existing.co')
        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={'email': 'existing.recruiter@example.com', 'email_verified': True},
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'expected-state'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = None

            response = self.client.get(
                '/auth/google/callback?state=expected-state&code=test-code'
            )

        self.assertEqual(response.status_code, 302)
        self.assertIn('/recruiter', response.headers['Location'])
        refreshed_user = User.get_by_email('existing.recruiter@example.com')
        self.assertIsNotNone(refreshed_user)
        self.assertEqual(refreshed_user.role, 'recruiter')

    def test_google_signin_remembers_step1_role_and_never_reprompts_onboarding(self):
        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={'email': 'repeat.google@example.com', 'email_verified': True},
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'expected-state-1'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = None

            first_response = self.client.get(
                '/auth/google/callback?state=expected-state-1&code=test-code-1'
            )
            self.assertEqual(first_response.status_code, 302)
            self.assertIn('/onboarding', first_response.headers['Location'])

            # User selects Recruiter on Step 1 -> stays in onboarding until company verified
            role_save = self.client.post('/api/onboarding/role', json={'role': 'recruiter'})
            self.assertEqual(role_save.status_code, 200)
            self.assertTrue(role_save.get_json()['success'])
            self.assertEqual(self.client.get('/onboarding').status_code, 200)

            # Once company is verified and onboarding completed, re-visiting /onboarding redirects to /recruiter/dashboard
            u = User.get_by_email('repeat.google@example.com')
            db = TestJobDatabase()
            db.save_company(u.id, {'company_name': 'Repeat Corp', 'website': 'https://repeat.io', 'industry': 'Tech'})
            db.update_company_verification(u.id, status='verified', method='work_email_otp', verified_domain='repeat.io')
            comp = self.client.post('/api/onboarding/complete', json={
                'role': 'recruiter',
                'company_name': 'Repeat Corp',
                'industry': 'Tech',
                'website': 'https://repeat.io',
            })
            self.assertEqual(comp.status_code, 200)

            revisit = self.client.get('/onboarding')
            self.assertEqual(revisit.status_code, 302)
            self.assertIn('/recruiter', revisit.headers['Location'])

            # Logout and sign in with Google a second time without any role param
            self.client.get('/logout')
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'expected-state-2'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = None

            second_response = self.client.get(
                '/auth/google/callback?state=expected-state-2&code=test-code-2'
            )
            self.assertEqual(second_response.status_code, 302)
            self.assertIn('/recruiter', second_response.headers['Location'])
            self.assertNotIn('/onboarding', second_response.headers['Location'])

    def test_profile_prefills_google_name_and_email_and_onboarding_unique_username_suggestions(self):
        db = TestJobDatabase()
        db.add_user('taken_handle', 'hashed_pw', email='taken@example.com')

        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={
                'email': 'musab.khan@example.com',
                'email_verified': True,
                'name': 'Musab Khan',
            },
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'expected-state-profile'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = None

            resp = self.client.get('/auth/google/callback?state=expected-state-profile&code=code-1')
            self.assertEqual(resp.status_code, 302)
            self.assertIn('/onboarding', resp.headers['Location'])

        # Live username check rejects duplicate (case-insensitive) and returns available suggestions
        dup_check = self.client.get('/api/onboarding/username-check?q=TAKEN_HANDLE')
        self.assertEqual(dup_check.status_code, 200)
        dup_data = dup_check.get_json()
        self.assertFalse(dup_data['available'])
        self.assertTrue(len(dup_data['suggestions']) >= 1)
        self.assertNotIn('taken_handle', dup_data['suggestions'])

        # Attempting to save duplicate username via onboarding fails with 409
        conflict_resp = self.client.post('/api/onboarding/role', json={
            'role': 'seeker',
            'username': 'Taken_Handle',
        })
        self.assertEqual(conflict_resp.status_code, 409)

        # Saving a unique typed username succeeds
        ok_resp = self.client.post('/api/onboarding/complete', json={
            'role': 'seeker',
            'username': 'musab_khan_dev',
        })
        self.assertEqual(ok_resp.status_code, 200)
        updated = User.get_by_email('musab.khan@example.com')
        self.assertEqual(updated.username, 'musab_khan_dev')

        # Profile displays extracted name + signed-in email and remains editable
        profile_get = self.client.get('/profile')
        self.assertEqual(profile_get.status_code, 200)
        self.assertIn(b'Musab Khan', profile_get.data)
        self.assertIn(b'musab.khan@example.com', profile_get.data)

        edit_resp = self.client.post('/profile', data={
            'full_name': 'Musab K. Edited',
            'email': 'musab.edited@example.com',
        }, follow_redirects=True)
        self.assertEqual(edit_resp.status_code, 200)
        self.assertIn(b'Musab K. Edited', edit_resp.data)
        self.assertIn(b'musab.edited@example.com', edit_resp.data)

    def test_onboarding_uploads_seeker_resume_via_multipart(self):
        from io import BytesIO
        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={'email': 'resume.onboarding@example.com', 'email_verified': True},
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'expected-state-resume'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = None
            self.client.get('/auth/google/callback?state=expected-state-resume&code=code-resume')

        onboarding_page = self.client.get('/onboarding')
        self.assertEqual(onboarding_page.status_code, 200)
        for marker in (
            b'Step 1 of 5',
            b'Step 2 of 5',
            b'Step 3 of 5',
            b'Step 4 of 5',
            b'Step 5 of 5',
            b'stepPill5',
            b'overflow: hidden',
            b'scrollbar-width: none',
        ):
            self.assertIn(marker, onboarding_page.data)

        missing_username = self.client.post(
            '/api/onboarding/complete',
            data={
                'role': 'seeker',
                'username': '',
                'resume': (BytesIO(b'Python Flask SQL Developer Experience'), 'my_resume.txt'),
            },
            content_type='multipart/form-data',
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )
        self.assertEqual(missing_username.status_code, 400)
        self.assertFalse(missing_username.get_json()['success'])

        missing_resume = self.client.post(
            '/api/onboarding/complete',
            data={
                'role': 'seeker',
                'username': 'resume_seeker_1',
            },
            content_type='multipart/form-data',
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )
        self.assertEqual(missing_resume.status_code, 400)
        self.assertFalse(missing_resume.get_json()['success'])
        user_before = User.get_by_email('resume.onboarding@example.com')
        self.assertFalse(user_before.onboarding_completed)

        resp = self.client.post(
            '/api/onboarding/complete',
            data={
                'role': 'seeker',
                'username': 'resume_seeker_1',
                'resume': (BytesIO(b'Python Flask SQL Developer Experience'), 'my_resume.txt'),
            },
            content_type='multipart/form-data',
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['success'])
        user = User.get_by_email('resume.onboarding@example.com')
        details = TestJobDatabase().get_user_details(user.id)
        self.assertIsNotNone(details)
        self.assertIn('my_resume.txt', details.get('resume_path') or '')

    def test_job_persistence(self):
        """Test adding a job via code and retrieving it."""
        db = TestJobDatabase()
        # Create user manually since we mocked the app flow
        db.add_user('tester2', 'hashed_pw')
        
        # Providing ALL required positional args for the Job dataclass
        job = Job(
            title="Test Role",
            company="Test Co", 
            location="Remote",
            salary="100k",
            link="http://test.com",
            description="Test desc",
            keywords=["python", "flask"],
            skills=["Python", "Flask"],
            experience="3 years",
            job_type="Contract",
            posted_date=datetime.now().strftime('%Y-%m-%d'),
            source="Manual",
            deadline=""
        )
        # Using ID 1 because add_user likely creates ID 1 in empty DB
        db.add_job(job, user_id=1)
        
        jobs, _ = db.get_jobs_for_user(1)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['title'], "Test Role")

    def test_job_deletion(self):
        """Test deleting a job."""
        db = TestJobDatabase()
        db.add_user('tester3', 'hashed_pw')
        
        # User ID here is 1 because new DB instance/file for each test?
        # Wait, setUp removes db file. Yes.
        
        job = Job(
            title="Delete Me",
            company="Test Co", 
            location="Remote",
            salary="100k",
            link="http://test.com",
            description="Test desc",
            keywords=[],
            skills=[],
            experience="1",
            job_type="Contract",
            posted_date=datetime.now().strftime('%Y-%m-%d'),
            source="Manual",
            deadline=""
        )
        db.add_job(job, user_id=1)
        
        # Get the job ID
        jobs, _ = db.get_jobs_for_user(1)
        self.assertEqual(len(jobs), 1)
        job_id = jobs[0]['id']
        
        # Delete
        success = db.delete_job(job_id, user_id=1)
        self.assertTrue(success)
        
        # Verify gone
        jobs_after, _ = db.get_jobs_for_user(1)
        self.assertEqual(len(jobs_after), 0)

    def test_user_job_isolation_and_demo_fallback(self):
        """Users with own scraped jobs do not see user 15 demo jobs; brand-new users get demo fallback."""
        db = TestJobDatabase()
        demo_id = db.add_user('demo_owner', 'hashed_pw', email='demo@example.com')
        # Seed a public demo job (user_id IS NULL) and a private user_id=15 job (must NOT leak)
        from database import connect_database
        conn = connect_database(self.test_db_path)
        conn.execute(
            """INSERT INTO jobs (job_hash, title, company, location, link, source, user_id, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            ('demo-hash-public', 'Demo Shared Role', 'DemoCo', 'Remote', 'https://example.com/demo-public', 'Demo', None, 'new'),
        )
        conn.execute(
            """INSERT INTO jobs (job_hash, title, company, location, link, source, user_id, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            ('private-hash-15', 'Private User 15 Role', 'PrivateCo', 'Remote', 'https://example.com/private15', 'LinkedIn', 15, 'new'),
        )
        conn.commit()
        conn.close()
        self.assertIsNotNone(demo_id)

        user_a = db.add_user('seeker_a', 'hashed_pw', email='seekera@example.com')
        user_b = db.add_user('seeker_b', 'hashed_pw', email='seekerb@example.com')

        # Brand-new user with 0 own jobs receives public demo seed fallback, never user_id=15's private job
        fallback_jobs, fallback_total = db.get_jobs_for_user(user_a)
        self.assertEqual(fallback_total, 1)
        self.assertEqual(fallback_jobs[0]['title'], 'Demo Shared Role')

        # Once user_a scrapes their own job, user_id=15 demo jobs are excluded
        job_a = Job(
            title='Flutter Mobile Engineer',
            company='AppLabs',
            location='Remote',
            salary='120k',
            link='https://example.com/flutter',
            description='Dart & Flutter role',
            keywords=['flutter'],
            skills=['Flutter', 'Dart'],
            experience='2 years',
            job_type='Full-time',
            posted_date=datetime.now().strftime('%Y-%m-%d'),
            source='Indeed',
            deadline='',
        )
        db.add_job(job_a, user_id=user_a)

        jobs_a, total_a = db.get_jobs_for_user(user_a)
        self.assertEqual(total_a, 1)
        self.assertEqual([j['title'] for j in jobs_a], ['Flutter Mobile Engineer'])
        counts_a = db.get_job_status_counts(user_a)
        self.assertEqual(counts_a['new'], 1)

        # User B gets their own scraped jobs independently without seeing User A or User 15
        job_b = Job(
            title='Rust Systems Developer',
            company='CoreSystems',
            location='Berlin',
            salary='140k',
            link='https://example.com/rust',
            description='Low-level Rust services',
            keywords=['rust'],
            skills=['Rust'],
            experience='4 years',
            job_type='Full-time',
            posted_date=datetime.now().strftime('%Y-%m-%d'),
            source='Indeed',
            deadline='',
        )
        db.add_job(job_b, user_id=user_b)

        jobs_b, total_b = db.get_jobs_for_user(user_b)
        self.assertEqual(total_b, 1)
        self.assertEqual([j['title'] for j in jobs_b], ['Rust Systems Developer'])

    def test_background_thread_fallback_tracks_progress_without_redis(self):
        """run_job_hunt_task and scrape_contacts_task succeed via local thread proxy even when Redis is unreachable."""
        import time
        from app import _dispatch_background_task, run_job_hunt_task, scrape_contacts_task, _get_local_task_result

        class _FakeHunter:
            def __init__(self, user_id, search_terms, location, experience, job_type, task=None, scan_mode='fast'):
                self.task = task

            def run(self):
                # Simulates real JobHunter calling update_state immediately at 5% and 90%
                self.task.update_state(state='PROGRESS', meta={'status': 'Initializing job hunt...', 'progress': 5, 'milestone': 'Initializing'})
                self.task.update_state(state='PROGRESS', meta={'status': 'Saved 2 new jobs', 'progress': 92, 'milestone': 'Saving'})

        with patch.object(run_job_hunt_task, 'delay', side_effect=ConnectionError('Redis down')), \
             patch('app.JobHunter', _FakeHunter):
            handle = _dispatch_background_task(run_job_hunt_task, 1, ['flutter'], 'Remote', '', '', 'fast')
            for _ in range(50):
                snap = _get_local_task_result(handle.id)
                if snap and snap['state'] in ('SUCCESS', 'FAILURE'):
                    break
                time.sleep(0.02)

            final_snap = _get_local_task_result(handle.id)
            self.assertIsNotNone(final_snap)
            self.assertEqual(final_snap['state'], 'SUCCESS')
            self.assertEqual(final_snap['info']['progress'], 100)

        with patch.object(scrape_contacts_task, 'delay', side_effect=ConnectionError('Redis down')), \
             patch('app.search_csv_repository_for_contacts', return_value=3):
            contact_handle = _dispatch_background_task(scrape_contacts_task, 1, ['Recruiter'])
            for _ in range(50):
                snap = _get_local_task_result(contact_handle.id)
                if snap and snap['state'] in ('SUCCESS', 'FAILURE'):
                    break
                time.sleep(0.02)

            contact_snap = _get_local_task_result(contact_handle.id)
            self.assertIsNotNone(contact_snap)
            self.assertEqual(contact_snap['state'], 'SUCCESS')
            self.assertEqual(contact_snap['info']['added_count'], 3)

    def test_postgres_statement_translates_like_to_ilike(self):
        """database._translate_statement converts SQLite LIKE to PostgreSQL case-insensitive ILIKE outside quotes."""
        from database import _translate_statement

        sql = "SELECT * FROM jobs WHERE title LIKE ? AND notes NOT LIKE ? AND tag = 'like_this'"
        translated = _translate_statement(sql)
        self.assertIn("title ILIKE %s", translated)
        self.assertIn("notes NOT ILIKE %s", translated)
        self.assertIn("'like_this'", translated)

    def test_google_oauth_flow_handles_quotes_json_and_localhost_redirect(self):
        """Google OAuth helper strips quotes, falls back to JSON, and ignores localhost redirect on public hosts."""
        import json as _json
        from app import _google_oauth_flow

        # 1. Strips accidental quotes/whitespace and overrides localhost redirect when host is public
        with patch.dict(os.environ, {
            'GOOGLE_CLIENT_ID': '  "quoted-client-id"  ',
            'GOOGLE_CLIENT_SECRET': " 'quoted-client-secret' ",
            'GOOGLE_OAUTH_REDIRECT_URI': 'http://localhost:5000/auth/google/callback',
        }, clear=False), app.test_request_context('/auth/google', base_url='https://app.jobsnap.me'):
            flow = _google_oauth_flow(state='abc')
            self.assertIsNotNone(flow)
            self.assertEqual(flow.client_config['client_id'], 'quoted-client-id')
            self.assertEqual(flow.client_config['client_secret'], 'quoted-client-secret')
            self.assertEqual(flow.redirect_uri, 'https://app.jobsnap.me/auth/google/callback')
            self.assertFalse(flow.autogenerate_code_verifier)
            auth_url, _ = flow.authorization_url(access_type='online', prompt='select_account')
            self.assertNotIn('code_challenge=', auth_url)

        # 2. Resolves credentials from GOOGLE_CREDENTIALS_JSON when explicit ID/secret are absent
        creds_json = _json.dumps({
            'web': {
                'client_id': 'json-client-id',
                'client_secret': 'json-client-secret',
            }
        })
        clean_env = {k: v for k, v in os.environ.items()
                     if k not in ('GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET', 'GOOGLE_OAUTH_CLIENT_ID', 'GOOGLE_OAUTH_CLIENT_SECRET')}
        clean_env['GOOGLE_CREDENTIALS_JSON'] = creds_json
        with patch.dict(os.environ, clean_env, clear=True), \
             app.test_request_context('/auth/google', base_url='https://app.jobsnap.me'):
            flow = _google_oauth_flow(state='xyz')
            self.assertIsNotNone(flow)
            self.assertEqual(flow.client_config['client_id'], 'json-client-id')
            self.assertEqual(flow.client_config['client_secret'], 'json-client-secret')

        # 3. Returns None when nothing is configured
        empty_env = {k: v for k, v in clean_env.items() if k != 'GOOGLE_CREDENTIALS_JSON'}
        with patch.dict(os.environ, empty_env, clear=True), \
             app.test_request_context('/auth/google', base_url='https://app.jobsnap.me'):
            self.assertIsNone(_google_oauth_flow(state='none'))

    def test_snap_chat_endpoint_and_dock_markup(self):
        """Test Snap assistant endpoint and dock visibility outside /onboarding."""
        with patch('app._send_email_verification_email') as send_verification:
            self.client.post('/register', data={
                'username': 'snaptester',
                'password': 'Password123',
                'email': 'snaptester@example.com',
                'confirm_password': 'Password123',
            })
            token = send_verification.call_args.args[1]
            self.client.get(f'/confirm-email/{token}')

        login_resp = self.client.post('/login', data={
            'username': 'snaptester',
            'password': 'Password123',
        }, follow_redirects=True)
        self.assertEqual(login_resp.status_code, 200)
        self.assertNotIn(b'id="snapDockRoot"', login_resp.data)

        complete_resp = self.client.post('/api/onboarding/complete', json={
            'role': 'seeker',
            'full_name': 'Snap Tester',
            'target_role': 'Backend Engineer',
        })
        self.assertEqual(complete_resp.status_code, 200)

        dash_resp = self.client.get('/dashboard')
        self.assertEqual(dash_resp.status_code, 200)
        self.assertIn(b'id="snapDockRoot"', dash_resp.data)
        self.assertIn(b'id="snapDockButton"', dash_resp.data)
        self.assertIn(b'Snapy', dash_resp.data)
        self.assertIn(b'id="snapDockGreetText"', dash_resp.data)
        self.assertIn(b'Spotted any problem or bug? Click here to report it to me!', dash_resp.data)

        empty_resp = self.client.post('/api/snapy/chat', json={'message': '   '})
        self.assertEqual(empty_resp.status_code, 400)
        self.assertFalse(empty_resp.get_json()['success'])

        clean_env = {
            k: v for k, v in os.environ.items()
            if k not in ('GEMINI_API_KEY', 'GOOGLE_API_KEY', 'CEREBRAS_API_KEY')
        }
        with patch.dict(os.environ, clean_env, clear=True):
            chat_resp = self.client.post('/api/snapy/chat', json={
                'message': 'How does AI Resume Match work?',
                'current_path': '/dashboard',
            })
        self.assertEqual(chat_resp.status_code, 200)
        payload = chat_resp.get_json()
        self.assertTrue(payload['success'])
        self.assertTrue(payload.get('reply', '').strip())
        self.assertIsInstance(payload.get('actions'), list)
        self.assertGreaterEqual(len(payload['actions']), 1)

    def test_google_signin_links_google_sub_and_skips_onboarding_on_return(self):
        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={
                'sub': 'google-sub-12345',
                'email': 'returning.google@example.com',
                'email_verified': True,
            },
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'state-sub-1'
                browser_session['google_oauth_mode'] = 'register'
                browser_session['google_oauth_role'] = None

            first_resp = self.client.get('/auth/google/callback?state=state-sub-1&code=c1')
            self.assertEqual(first_resp.status_code, 302)
            self.assertIn('/onboarding', first_resp.headers['Location'])
            set_cookies = first_resp.headers.getlist('Set-Cookie')
            self.assertTrue(any('remember_token=' in c for c in set_cookies))

            # Completing Step 1 persists role; verifying company completes recruiter onboarding
            role_resp = self.client.post('/api/onboarding/role', json={'role': 'recruiter'})
            self.assertEqual(role_resp.status_code, 200)
            linked_user = User.get_by_google_sub('google-sub-12345')
            self.assertIsNotNone(linked_user)
            db = TestJobDatabase()
            db.save_company(linked_user.id, {'company_name': 'Return Co', 'website': 'https://return.co', 'industry': 'Tech'})
            db.update_company_verification(linked_user.id, status='verified', method='work_email_otp', verified_domain='return.co')
            db.complete_user_onboarding(linked_user.id, 'recruiter')

            # Logout and sign up/in with Google again (even via mode='register')
            self.client.get('/logout')
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'state-sub-2'
                browser_session['google_oauth_mode'] = 'register'
                browser_session['google_oauth_role'] = None

            second_resp = self.client.get('/auth/google/callback?state=state-sub-2&code=c2')
            self.assertEqual(second_resp.status_code, 302)
            self.assertIn('/recruiter', second_resp.headers['Location'])
            self.assertNotIn('/onboarding', second_resp.headers['Location'])

    def test_google_signin_matches_legacy_user_details_email_without_duplicating(self):
        database = TestJobDatabase()
        legacy_id = database.add_user(
            'legacy_user',
            'hashed-pw',
            role='recruiter',
            email=None,
            account_status='active',
            onboarding_completed=True,
        )
        database.save_user_details(legacy_id, {'email': 'Legacy.User@example.com', 'full_name': 'Legacy User'})
        database.save_company(legacy_id, {'company_name': 'Legacy Corp', 'website': 'https://legacy.co', 'industry': 'Tech'})
        database.update_company_verification(legacy_id, status='verified', method='work_email_otp', verified_domain='legacy.co')
        database.save_company(legacy_id, {'company_name': 'Legacy Corp', 'website': 'https://legacy.co', 'industry': 'Tech'})
        database.update_company_verification(legacy_id, status='verified', method='work_email_otp', verified_domain='legacy.co')

        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={
                'sub': 'google-sub-legacy-1',
                'email': 'legacy.user@example.com',
                'email_verified': True,
            },
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'state-legacy'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = None

            resp = self.client.get('/auth/google/callback?state=state-legacy&code=c-legacy')

        self.assertEqual(resp.status_code, 302)
        self.assertIn('/recruiter', resp.headers['Location'])
        self.assertNotIn('/onboarding', resp.headers['Location'])
        matched = User.get_by_google_sub('google-sub-legacy-1')
        self.assertIsNotNone(matched)
        self.assertEqual(matched.id, legacy_id)
        self.assertEqual(matched.email, 'legacy.user@example.com')

    def test_google_signin_auto_heals_established_user_stuck_in_onboarding(self):
        database = TestJobDatabase()
        user_id = database.add_user(
            'established_user',
            'hashed-pw',
            role='seeker',
            email='established@example.com',
            account_status='active',
            onboarding_completed=False,
        )
        database.save_user_details(user_id, {'resume_path': 'uploads/1/resume.pdf'})

        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={
                'sub': 'google-sub-established',
                'email': 'established@example.com',
                'email_verified': True,
            },
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'state-established'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = None

            resp = self.client.get('/auth/google/callback?state=state-established&code=c-est')

        self.assertEqual(resp.status_code, 302)
        self.assertIn('/dashboard', resp.headers['Location'])
        self.assertNotIn('/onboarding', resp.headers['Location'])
        healed = User.get(user_id)
        self.assertTrue(healed.onboarding_completed)

    def test_onboarding_template_persists_step1_role_and_aligns_username_length(self):
        database = TestJobDatabase()
        database.add_user(
            'onboard_ui',
            'hashed-pw',
            role='seeker',
            email='onboard_ui@example.com',
            account_status='active',
            onboarding_completed=False,
        )
        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        with patch.dict(os.environ, {'GOOGLE_CLIENT_ID': 'test-client-id'}), patch(
            'app._google_oauth_flow', return_value=flow
        ), patch(
            'app.id_token.verify_oauth2_token',
            return_value={'email': 'onboard_ui@example.com', 'email_verified': True},
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'state-ui'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = None
            self.client.get('/auth/google/callback?state=state-ui&code=c-ui')

        page = self.client.get('/onboarding')
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'/api/onboarding/role', page.data)
        self.assertIn(b'onboardingSkipResumeBtn', page.data)
        self.assertIn(b'maxlength="24"', page.data)

    def test_generate_short_username_always_meets_minimum_length(self):
        from app import _generate_short_username
        short_handle = _generate_short_username('ab@example.com')
        self.assertGreaterEqual(len(short_handle), 3)
        self.assertRegex(short_handle, r'^[a-z0-9][a-z0-9._-]{2,23}$')

    def test_scraper_pre_deduplicates_existing_db_jobs_before_detail_fetch(self):
        from app import EnhancedJobScraper
        database = TestJobDatabase()
        user_id = database.add_user(
            'dedupe_user',
            'hashed-pw',
            role='seeker',
            email='dedupe@example.com',
            account_status='active',
        )
        existing_job = Job(
            title='Python Developer',
            company='Acme Corp',
            location='Mumbai',
            salary='N/A',
            link='https://example.com/jobs/1',
            description='Existing job description',
            keywords=['Python'],
            skills=['python'],
            experience='1-3 years',
            job_type='Full-time',
            posted_date='2 days ago',
            source='LinkedIn',
            deadline='N/A',
        )
        self.assertTrue(database.add_job(existing_job, user_id=user_id, sync_calendar=False))

        scraper = EnhancedJobScraper(
            search_terms=['Python'],
            location='Mumbai',
            experience='',
            job_type='',
            user_id=user_id,
            scan_mode='fast',
        )
        scraper.existing_hashes = database.get_existing_job_hashes(user_id)
        cards = [
            {'title': 'Python Developer', 'company': 'Acme Corp', 'location': 'Mumbai', 'link': 'https://example.com/jobs/1'},
            {'title': 'Operations Coordinator', 'company': 'Beta Inc', 'location': 'Delhi', 'link': 'https://example.com/jobs/2'},
            {'title': 'Senior Python Engineer', 'company': 'Gamma Labs', 'location': 'Mumbai', 'link': 'https://example.com/jobs/3'},
        ]

        filtered = scraper._filter_and_prioritize_cards(cards, 'Python')
        self.assertEqual(len(filtered), 2)
        self.assertNotIn('Acme Corp', [c['company'] for c in filtered])
        self.assertEqual(filtered[0]['company'], 'Gamma Labs')

    def test_linkedin_scraper_uses_guest_fragment_and_trips_429_circuit_breaker(self):
        from app import EnhancedJobScraper, _SCRAPE_CACHE
        database = TestJobDatabase()
        user_id = database.add_user(
            'breaker_user',
            'hashed-pw',
            role='seeker',
            email='breaker@example.com',
            account_status='active',
        )
        cards_html = ''.join(
            f'''
            <div class="base-card" data-entity-urn="urn:li:jobPosting:100000{i}">
                <h3 class="base-search-card__title">Python Engineer {i}</h3>
                <h4 class="base-search-card__subtitle">TechCo {i}</h4>
                <span class="job-search-card__location">Mumbai</span>
                <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/python-engineer-{i}-100000{i}">Apply</a>
                <time>1 day ago</time>
            </div>
            '''
            for i in range(1, 5)
        )
        list_resp = MagicMock(status_code=200, content=cards_html.encode('utf-8'))
        rate_limit_resp = MagicMock(status_code=429, content=b'Too Many Requests')

        detail_urls = []
        mock_session = MagicMock()

        def fake_get(url, **kwargs):
            if 'seeMoreJobPostings' in url:
                return list_resp
            detail_urls.append(url)
            return rate_limit_resp

        mock_session.get.side_effect = fake_get
        scraper = EnhancedJobScraper(
            search_terms=['Python'],
            location='Mumbai',
            experience='',
            job_type='',
            user_id=user_id,
            scan_mode='fast',
        )

        _SCRAPE_CACHE.clear()
        try:
            with patch('app.LINKEDIN_DETAIL_MAX_WORKERS', 1), patch('app.time.sleep'), patch.object(
                scraper, '_get_http_session', return_value=mock_session
            ):
                jobs = scraper.scrape_linkedin_jobs('Python')
        finally:
            _SCRAPE_CACHE.clear()

        self.assertEqual(len(jobs), 4)
        self.assertEqual(len(detail_urls), 2)
        for url in detail_urls:
            self.assertTrue(url.startswith('https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/100000'))
        for job in jobs:
            self.assertEqual(job.source, 'LinkedIn')
            self.assertEqual(job.description, 'N/A')

    def test_add_jobs_batch_inserts_in_single_transaction_and_deduplicates(self):
        database = TestJobDatabase()
        user_id = database.add_user(
            'batch_user',
            'hashed-pw',
            role='seeker',
            email='batch@example.com',
            account_status='active',
        )
        job1 = Job(
            title='Backend Developer',
            company='Nova Systems',
            location='Remote',
            salary='12-16 LPA',
            link='https://example.com/j/1',
            description='Python backend role',
            keywords=['Python'],
            skills=['python', 'sql'],
            experience='2-4 years',
            job_type='Full-time',
            posted_date='1 day ago',
            source='LinkedIn',
            deadline='N/A',
        )
        job1_dup = Job(
            title='Backend Developer',
            company='Nova Systems',
            location='Remote',
            salary='12-16 LPA',
            link='https://example.com/j/1-dup',
            description='Duplicate listing',
            keywords=['Python'],
            skills=['python'],
            experience='2-4 years',
            job_type='Full-time',
            posted_date='1 day ago',
            source='LinkedIn',
            deadline='N/A',
        )
        job2 = Job(
            title='ML Engineer',
            company='Orbit AI',
            location='Bengaluru',
            salary='18-24 LPA',
            link='https://example.com/j/2',
            description='Build ML pipelines',
            keywords=['AI'],
            skills=['python'],
            experience='1-3 years',
            job_type='Full-time',
            posted_date='Today',
            source='Internshala',
            deadline='2026-12-31',
        )

        with patch('app.GoogleCalendarManager') as mock_cal:
            inserted_count, deadline_jobs = database.add_jobs_batch([job1, job1_dup, job2], user_id=user_id)

        mock_cal.assert_not_called()
        self.assertEqual(inserted_count, 2)
        self.assertEqual(len(deadline_jobs), 1)
        self.assertEqual(deadline_jobs[0]['title'], 'ML Engineer')
        self.assertEqual(len(database.get_existing_job_hashes(user_id)), 2)

    def test_job_hunter_skips_eager_emailer_and_completes_without_gmail_credentials(self):
        from app import EnhancedJobScraper, JobHunter
        database = TestJobDatabase()
        user_id = database.add_user(
            'hunter_user',
            'hashed-pw',
            role='seeker',
            email='hunter@example.com',
            account_status='active',
        )
        sample_job = Job(
            title='Full Stack Engineer',
            company='Vertex Labs',
            location='Mumbai',
            salary='15 LPA',
            link='https://example.com/j/99',
            description='React and Flask engineering role',
            keywords=['Flask'],
            skills=['python', 'react'],
            experience='1-3 years',
            job_type='Full-time',
            posted_date='1 day ago',
            source='LinkedIn',
            deadline='N/A',
        )

        with patch('app.SmartEmailer') as mock_emailer, patch.object(
            EnhancedJobScraper, 'scrape_all_sources', return_value=[sample_job]
        ):
            hunter = JobHunter(
                user_id=user_id,
                search_terms=['Flask'],
                location='Mumbai',
                scan_mode='fast',
            )
            self.assertIsNone(hunter.emailer)
            mock_emailer.assert_not_called()
            hunter.run()
            mock_emailer.assert_not_called()

        self.assertEqual(len(database.get_existing_job_hashes(user_id)), 1)

    def test_scrape_cache_returns_cached_results_within_ttl(self):
        from app import EnhancedJobScraper, _SCRAPE_CACHE
        database = TestJobDatabase()
        user_id = database.add_user(
            'cache_user',
            'hashed-pw',
            role='seeker',
            email='cache@example.com',
            account_status='active',
        )
        list_html = '''
        <div class="base-card" data-entity-urn="urn:li:jobPosting:9998887">
            <h3 class="base-search-card__title">Flask Backend Engineer</h3>
            <h4 class="base-search-card__subtitle">CloudScale</h4>
            <span class="job-search-card__location">Pune</span>
            <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/flask-backend-9998887">View</a>
            <time>2 days ago</time>
        </div>
        '''
        detail_html = '<div class="show-more-less-html__markup">Build Python APIs with Flask and SQL.</div>'
        list_resp = MagicMock(status_code=200, content=list_html.encode('utf-8'))
        detail_resp = MagicMock(status_code=200, content=detail_html.encode('utf-8'))

        mock_session = MagicMock()
        mock_session.get.side_effect = lambda url, **kwargs: list_resp if 'seeMoreJobPostings' in url else detail_resp

        scraper = EnhancedJobScraper(
            search_terms=['Flask'],
            location='Pune',
            experience='',
            job_type='',
            user_id=user_id,
            scan_mode='fast',
        )

        _SCRAPE_CACHE.clear()
        try:
            with patch('app.time.sleep'), patch.object(scraper, '_get_http_session', return_value=mock_session):
                first_jobs = scraper.scrape_linkedin_jobs('Flask')
                second_jobs = scraper.scrape_linkedin_jobs('Flask')
        finally:
            _SCRAPE_CACHE.clear()

        self.assertEqual(len(first_jobs), 1)
        self.assertEqual(len(second_jobs), 1)
        self.assertEqual(second_jobs[0].title, 'Flask Backend Engineer')
        self.assertIn('Build Python APIs', second_jobs[0].description)
        self.assertEqual(mock_session.get.call_count, 2)

    def test_format_job_description_api_uses_ai_and_caches_result(self):
        from app import _JD_FORMAT_CACHE
        database = TestJobDatabase()
        user_id = database.add_user(
            'jd_ai_user',
            generate_password_hash('password123'),
            role='seeker',
            email='jd_ai@example.com',
            account_status='active',
            onboarding_completed=True,
        )
        job = Job(
            title='Backend Engineer',
            company='FastCorp',
            location='Mumbai',
            salary='15 LPA',
            link='https://example.com/j/fmt-1',
            description='Responsibilities:\n- Build Flask APIs\n- Optimize SQL queries\nRequirements:\n- 2+ years Python',
            keywords=['Python'],
            skills=['python', 'flask'],
            experience='2+ years',
            job_type='Full-time',
            posted_date='Today',
            source='LinkedIn',
            deadline='N/A',
        )
        database.add_job(job, user_id=user_id, sync_calendar=False)
        jobs, _ = database.get_jobs_for_user(user_id, limit=1)
        job_id = jobs[0]['id']

        self.client.post('/login', data={'username': 'jd_ai_user', 'password': 'password123'})
        ai_payload = {
            'summary': 'Backend Python role building Flask APIs at FastCorp.',
            'sections': [
                {'title': 'Responsibilities', 'items': ['Build Flask APIs', 'Optimize SQL queries']},
                {'title': 'Requirements', 'items': ['2+ years Python']},
            ],
        }

        _JD_FORMAT_CACHE.clear()
        try:
            with patch.dict(os.environ, {'GEMINI_API_KEY': 'test-key'}), patch(
                'app.safe_ai_request', return_value=ai_payload
            ) as mock_ai:
                first_resp = self.client.post(f'/api/jobs/{job_id}/format-description')
                second_resp = self.client.post(f'/api/jobs/{job_id}/format-description')
        finally:
            _JD_FORMAT_CACHE.clear()

        self.assertEqual(first_resp.status_code, 200)
        first_json = first_resp.get_json()
        self.assertTrue(first_json['success'])
        self.assertEqual(first_json['mode'], 'ai')
        self.assertFalse(first_json['cached'])
        self.assertEqual(len(first_json['formatted']['sections']), 2)

        self.assertEqual(second_resp.status_code, 200)
        second_json = second_resp.get_json()
        self.assertTrue(second_json['cached'])
        self.assertEqual(mock_ai.call_count, 1)

    def test_format_job_description_api_falls_back_fast_when_ai_fails(self):
        from app import _JD_FORMAT_CACHE
        database = TestJobDatabase()
        user_id = database.add_user(
            'jd_fast_user',
            generate_password_hash('password123'),
            role='seeker',
            email='jd_fast@example.com',
            account_status='active',
            onboarding_completed=True,
        )
        job = Job(
            title='Data Analyst',
            company='MetricCo',
            location='Remote',
            salary='12 LPA',
            link='https://example.com/j/fmt-2',
            description='Responsibilities:\n- Build dashboards\n- Clean SQL tables\nRequirements:\n- Strong SQL and Python',
            keywords=['SQL'],
            skills=['sql', 'python'],
            experience='1-2 years',
            job_type='Full-time',
            posted_date='Today',
            source='LinkedIn',
            deadline='N/A',
        )
        database.add_job(job, user_id=user_id, sync_calendar=False)
        jobs, _ = database.get_jobs_for_user(user_id, limit=1)
        job_id = jobs[0]['id']

        self.client.post('/login', data={'username': 'jd_fast_user', 'password': 'password123'})

        _JD_FORMAT_CACHE.clear()
        try:
            with patch.dict(os.environ, {'GEMINI_API_KEY': 'test-key'}), patch(
                'app.safe_ai_request', side_effect=RuntimeError('Upstream timeout')
            ):
                resp = self.client.post(f'/api/jobs/{job_id}/format-description')
        finally:
            _JD_FORMAT_CACHE.clear()

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['mode'], 'fast')
        self.assertGreaterEqual(len(data['formatted']['sections']), 2)

    def test_job_details_page_has_valid_ai_format_wiring_without_fake_delay(self):
        database = TestJobDatabase()
        user_id = database.add_user(
            'jd_ui_user',
            generate_password_hash('password123'),
            role='seeker',
            email='jd_ui@example.com',
            account_status='active',
            onboarding_completed=True,
        )
        job = Job(
            title='Frontend Developer',
            company='PixelWorks',
            location='Bengaluru',
            salary='14 LPA',
            link='https://example.com/j/fmt-3',
            description='Build fast React interfaces and design systems.',
            keywords=['React'],
            skills=['react'],
            experience='1-3 years',
            job_type='Full-time',
            posted_date='Today',
            source='LinkedIn',
            deadline='N/A',
        )
        database.add_job(job, user_id=user_id, sync_calendar=False)
        jobs, _ = database.get_jobs_for_user(user_id, limit=1)
        job_id = jobs[0]['id']

        self.client.post('/login', data={'username': 'jd_ui_user', 'password': 'password123'})
        page = self.client.get(f'/job/{job_id}')
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'Frontend Developer | PixelWorks | AI JobSnap', page.data)
        self.assertIn(b'How you match', page.data)
        self.assertIn(b'Meet the hiring team', page.data)
        self.assertIn(b'About the job', page.data)
        self.assertIn(b'snapyConfirmForm', page.data)
        self.assertIn(b'snapy-toast-stack', page.data)
        self.assertNotIn(b'return confirm(', page.data)
        self.assertIn(b'Format with AI', page.data)
        self.assertIn(b'/api/jobs/', page.data)
        self.assertNotIn(b'const duration = 5000', page.data)
        self.assertNotIn(b'bulletSplitRegex', page.data)

        # Verify opaque slug URL works and does not expose sequential job_id
        from app import build_job_slug_token
        slug_token = build_job_slug_token(jobs[0])
        self.assertTrue(slug_token.startswith('frontend-developer-pixelworks-'))
        self.assertNotIn(f'-{job_id}', slug_token)
        slug_page = self.client.get(f'/jobs/{slug_token}')
        self.assertEqual(slug_page.status_code, 200)
        self.assertIn(b'Frontend Developer | PixelWorks | AI JobSnap', slug_page.data)
        bad_slug = self.client.get('/jobs/frontend-developer-pixelworks-INVALID000')
        self.assertEqual(bad_slug.status_code, 302)

    def test_google_signin_saves_avatar_and_onboarding_shows_account_and_switch_option(self):
        flow = MagicMock()
        flow.credentials.id_token = 'verified-id-token'
        pfp_url = 'https://lh3.googleusercontent.com/a/test-user-avatar'
        with patch.dict(os.environ, {
            'GOOGLE_CLIENT_ID': 'test-client-id',
            'GOOGLE_CLIENT_SECRET': 'test-client-secret',
        }), patch('app._google_oauth_flow', return_value=flow), patch(
            'app.id_token.verify_oauth2_token',
            return_value={
                'sub': 'google-sub-pfp-1',
                'email': 'pfp.user@example.com',
                'email_verified': True,
                'name': 'Alex Rivera',
                'picture': pfp_url,
            },
        ):
            with self.client.session_transaction() as browser_session:
                browser_session['google_oauth_state'] = 'state-pfp'
                browser_session['google_oauth_mode'] = 'login'
                browser_session['google_oauth_role'] = None

            resp = self.client.get('/auth/google/callback?state=state-pfp&code=c-pfp')

        self.assertEqual(resp.status_code, 302)
        self.assertIn('/onboarding', resp.headers['Location'])

        saved_user = User.get_by_email('pfp.user@example.com')
        self.assertIsNotNone(saved_user)
        self.assertEqual(saved_user.avatar_url, pfp_url)

        page = self.client.get('/onboarding')
        self.assertEqual(page.status_code, 200)
        self.assertIn(pfp_url.encode('utf-8'), page.data)
        self.assertIn(b'pfp.user@example.com', page.data)
        self.assertIn(b'Google Account', page.data)
        self.assertIn(b'/switch-account', page.data)
        self.assertIn(b'Switch account', page.data)

    def test_switch_account_logs_out_and_redirects_to_google_account_picker(self):
        database = TestJobDatabase()
        database.add_user(
            'switch_user',
            generate_password_hash('password123'),
            role='seeker',
            email='switch@example.com',
            account_status='active',
            onboarding_completed=False,
        )
        self.client.post('/login', data={'username': 'switch_user', 'password': 'password123'})

        with patch.dict(os.environ, {
            'GOOGLE_CLIENT_ID': 'test-client-id',
            'GOOGLE_CLIENT_SECRET': 'test-client-secret',
        }):
            resp = self.client.get('/switch-account')

        self.assertEqual(resp.status_code, 302)
        self.assertIn('/auth/google?mode=login', resp.headers['Location'])

        after_logout = self.client.get('/onboarding')
        self.assertEqual(after_logout.status_code, 302)
        self.assertIn('/login', after_logout.headers['Location'])

    def test_assisted_apply_beta_notice_and_portal_fallback(self):
        database = TestJobDatabase()
        database.add_user(
            'assisted_tester',
            generate_password_hash('password123'),
            role='seeker',
            email='assisted@example.com',
            account_status='active',
            onboarding_completed=True,
        )
        user = User.get_by_username('assisted_tester')
        self.client.post('/login', data={'username': 'assisted_tester', 'password': 'password123'})

        # Insert a test job with an external portal link
        database.add_job(
            Job(
                title='Senior Cloud Engineer',
                company='Stripe',
                location='Remote',
                salary='$150k - $180k',
                link='https://stripe.com/jobs/senior-cloud-engineer',
                description='Design and scale cloud systems.',
                keywords=['Cloud', 'AWS'],
                skills=['aws', 'python'],
                experience='3-5 years',
                job_type='Full-time',
                posted_date='Today',
                source='LinkedIn',
                deadline='N/A',
            ),
            user_id=user.id,
            sync_calendar=False,
        )
        jobs, _ = database.get_jobs_for_user(user.id, limit=1)
        self.assertEqual(len(jobs), 1)
        job_id = jobs[0]['id']

        # Call assisted_apply endpoint (returns ready Copilot kit instead of dead beta notice)
        resp = self.client.post(f'/assisted_apply/{job_id}')
        self.assertEqual(resp.status_code, 200)
        payload = resp.get_json()
        self.assertEqual(payload.get('status'), 'ready')
        self.assertTrue((payload.get('bookmarklet_href') or '').startswith('javascript:'))
        self.assertIn('Senior Cloud Engineer', payload.get('cover_letter', ''))
        self.assertEqual(payload.get('portal_url'), 'https://stripe.com/jobs/senior-cloud-engineer')

        # Calling on non-existent job returns 404
        resp_404 = self.client.post('/assisted_apply/999999')
        self.assertEqual(resp_404.status_code, 404)
        self.assertEqual(resp_404.get_json().get('status'), 'error')

    def test_learning_path_allows_custom_role_and_loads_themed_selects(self):
        database = TestJobDatabase()
        database.add_user(
            'role_tester',
            generate_password_hash('password123'),
            role='seeker',
            email='role_tester@example.com',
            account_status='active',
            onboarding_completed=True,
        )
        self.client.post('/login', data={'username': 'role_tester', 'password': 'password123'})

        page = self.client.get('/learning_path')
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'id="target-benchmark-role-input"', page.data)
        self.assertIn(b'Use custom role:', page.data)
        self.assertIn(b'themed-selects-script', page.data)

        from skill_gap_service import SkillGapService
        svc = SkillGapService()
        with patch('skill_gap_service.safe_ai_request', return_value={
            'strong_skills': ['Rust'],
            'improving_skills': ['C++'],
            'missing_skills': ['RTOS'],
            'readiness_score': 72,
        }) as mocked_ai:
            res = svc.analyze('Embedded Rust Firmware Engineer', ['Rust', 'C++'], [])
            self.assertEqual(res['readiness_score'], 72)
            self.assertNotIn('error', res)
            mocked_ai.assert_called_once()

    def test_email_signup_without_username_defers_handle_to_onboarding(self):
        with patch('app._send_email_verification_email') as send_verification:
            resp = self.client.post('/register', data={
                'email': 'nohandle.user@example.com',
                'password': 'Password123',
            })
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b'Check your email', resp.data)
            token = send_verification.call_args.args[1]

        created = User.get_by_email('nohandle.user@example.com')
        self.assertIsNotNone(created)
        self.assertTrue(bool(created.username))
        self.assertEqual(created.account_status, 'pending')

        verified = self.client.get(f'/confirm-email/{token}')
        self.assertEqual(verified.status_code, 200)

        logged_in = self.client.post('/login', data={
            'username': 'nohandle.user@example.com',
            'password': 'Password123',
        }, follow_redirects=True)
        self.assertEqual(logged_in.status_code, 200)
        self.assertIn(b'Step 1 of 5', logged_in.data)

if __name__ == '__main__':
    unittest.main()
