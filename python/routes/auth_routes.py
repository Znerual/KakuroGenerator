"""
Authentication routes for Kakuro Generator.
Handles registration, login, OAuth, email verification, and password reset.
"""

from fastapi import APIRouter, Depends, Form, HTTPException, status, Request, Response, BackgroundTasks
from fastapi.responses import RedirectResponse
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from pydantic import BaseModel, EmailStr
from typing import Optional
import secrets
import uuid
from datetime import datetime, timezone, timedelta

from kakuro.database import get_db
from kakuro.models import User, AuthLog
from kakuro.auth import (
    hash_password,
    verify_password,
    create_access_token,
    create_refresh_token,
    generate_verification_code,
    create_password_reset_token,
    verify_password_reset_token,
    get_current_user,
    get_current_user_and_session,
    get_required_user,
    is_session_active,
    password_fingerprint,
    session_id_from_token,
)
from kakuro.oauth import (
    get_oauth_authorize_redirect,
    get_google_user_info,
    get_facebook_user_info,
    get_apple_user_info
)
from kakuro.email_service import (
    send_verification_email,
    send_password_reset_email,
    send_welcome_email
)
from kakuro.analytics import start_user_session, end_user_session, end_all_user_sessions
from kakuro.performance import log_auth_attempt, Timer
import kakuro.config as config

router = APIRouter(prefix="/auth", tags=["authentication"])

limiter = Limiter(key_func=get_remote_address)

# Wrong guesses allowed per 6-digit verification code
MAX_VERIFICATION_ATTEMPTS = 5
MAX_RESENT_CODES_PER_DAY = 10
MAX_USERNAME_LENGTH = 30


# Request/Response Models
class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    username: Optional[str] = None
    full_name: Optional[str] = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


class RefreshTokenRequest(BaseModel):
    refresh_token: str


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class UsernameRequest(BaseModel):
    username: str


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: str


class AuthResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: dict


class MessageResponse(BaseModel):
    message: str


# Registration Endpoints
@router.post("/register", response_model=MessageResponse)
@limiter.limit("5/minute")
async def register(register_data: RegisterRequest, request: Request,  background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """
    Register a new user with email and password.
    Sends verification code via email.
    """
    # Check if user already exists
    existing_user = db.query(User).filter(User.email == register_data.email).first()
    if existing_user:
        if not existing_user.email_verified:
            # User exists but is not verified -> Prompt for verification
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account exists but is not verified. Please check your email for the code."
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered"
            )
    
    # Check username uniqueness if provided
    if register_data.username:
        existing_username = db.query(User).filter(User.username == register_data.username).first()
        if existing_username:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Username already taken"
            )
    
    # Generate verification code
    verification_code = generate_verification_code()
    # Use config hours or default to 15 minutes if not set in config for codes
    expire_hours = getattr(config, 'EMAIL_VERIFICATION_EXPIRE_HOURS', 0.25)
    code_expires = datetime.now(timezone.utc) + timedelta(hours=expire_hours)
    
    # Create new user
    user_id = str(uuid.uuid4())
    new_user = User(
        id=user_id,
        email=register_data.email,
        username=register_data.username,
        password_hash=hash_password(register_data.password),
        full_name=register_data.full_name,
        email_verified=False,
        verification_code=verification_code,
        verification_code_expires_at=code_expires
    )
    
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    
    # Log registration
    log_auth_attempt(db, register_data.email, "REGISTER", "SUCCESS", request, user_id=user_id)
    
    # Send verification email
    if config.is_resend_configured():
        background_tasks.add_task(send_verification_email, register_data.email, verification_code, register_data.full_name or register_data.username)
        return {"message": "Registration successful! Please check your email for a verification code."}
    else:
        # If email not configured, print code to console for dev ONLY IF DEBUG IS ON
        if config.DEBUG:
            print(f"DEV MODE: Verification code for {register_data.email} is {verification_code}")
            return {"message": f"DEV MODE: Verification code is {verification_code}"}
        else:
            return {"message": "Verification code sent (Dev mode hidden)"}



@router.post("/login", response_model=AuthResponse)
@limiter.limit("5/minute")
async def login(login_data: LoginRequest, request: Request, db: Session = Depends(get_db)):
    """
    Login with email and password.
    Returns access and refresh tokens.
    """
    # Find user
    user = db.query(User).filter(User.email == login_data.email).first()
    if not user or not user.password_hash:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )
    
    # Verify password
    if not verify_password(login_data.password, user.password_hash):
        log_auth_attempt(db, login_data.email, "LOGIN", "FAILURE", request, user_id=user.id, reason="Invalid password")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )
    
    # Check if email is verified
    if not user.email_verified:
        log_auth_attempt(db, login_data.email, "LOGIN", "FAILURE", request, user_id=user.id, reason="Email not verified")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email address before logging in. Check your inbox for the verification link."
        )
    
    # Update last login
    user.last_login = datetime.now(timezone.utc)

    # --- ANALYTICS START ---
    # Determine device type from user agent (simple heuristic)
    ua = request.headers.get("user-agent", "").lower()
    device_type = "mobile" if "mobile" in ua else "desktop"
    
    # Create Database Session Record
    session = start_user_session(db, user.id, request, device_type)
    # --- ANALYTICS END ---
    
    db.commit()
    
    # Log successful login
    log_auth_attempt(db, login_data.email, "LOGIN", "SUCCESS", request, user_id=user.id)
    
    # Generate tokens
    access_token = create_access_token(user.id, session.id)
    refresh_token = create_refresh_token(user.id, session.id)
    
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "user": user.to_dict()
    }

@router.post("/logout", response_model=MessageResponse)
async def logout(
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Logs out the user by marking the session as ended in the database.
    This revokes the session's access and refresh tokens. An expired but genuine
    token is accepted here, so that logging out never needs a refresh first.
    """
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token:
        session_id = session_id_from_token(token)
        if session_id:
            end_user_session(db, session_id)
    
    return {"message": "Logged out successfully"}


@router.post("/refresh", response_model=AuthResponse)
async def refresh_access_token(request: RefreshTokenRequest, db: Session = Depends(get_db)):
    """
    Refresh access token using refresh token.
    """
    from kakuro.auth import decode_token
    
    # Decode refresh token
    payload = decode_token(request.refresh_token, expected_type="refresh")
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token"
        )
    
    user_id = payload.get("sub")
    session_id = payload.get("sid")

    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload"
        )

    if not is_session_active(db, user_id, session_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has ended"
        )
    
    # Find user
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found"
        )
    
    # Generate new tokens
    new_access_token = create_access_token(user.id, session_id)
    new_refresh_token = create_refresh_token(user.id, session_id)
    
    return {
        "access_token": new_access_token,
        "refresh_token": new_refresh_token,
        "token_type": "bearer",
        "user": user.to_dict()
    }


# Email Verification Endpoints
@router.post("/verify-email", response_model=AuthResponse)
@limiter.limit("5/minute")
async def verify_email(
    request_data: VerifyEmailRequest, 
    request: Request, 
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db)
):
    """
    Verify user's email address using the 6-digit code.
    """
    # 1. Find user by email. Unknown, already verified and code-less accounts get the
    #    same answer as a wrong code; a verified account never receives tokens here.
    invalid_code = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Invalid verification code"
    )
    user = db.query(User).filter(User.email == request_data.email).first()
    if not user or user.email_verified or not user.verification_code:
        raise invalid_code

    # 2. Count the attempt before comparing, so parallel guesses cannot exceed the limit
    db.query(User).filter(User.id == user.id).update(
        {User.verification_attempts: func.coalesce(User.verification_attempts, 0) + 1},
        synchronize_session=False
    )
    db.commit()
    db.refresh(user)
    if user.verification_attempts > MAX_VERIFICATION_ATTEMPTS:
        log_auth_attempt(db, user.email, "EMAIL_VERIFICATION", "LOCKED", request, user_id=user.id)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many wrong attempts. Please request a new code."
        )

    # 3. Validate Code (constant-time comparison)
    if not secrets.compare_digest(user.verification_code.encode(), request_data.code.encode()):
        raise invalid_code

    # 4. Check Expiration
    now = datetime.now(timezone.utc)
    expires_at = user.verification_code_expires_at
    if expires_at and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if expires_at and expires_at < now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verification code has expired. Please request a new one."
        )

    # 5. Success - Mark verified and clear code
    # A provider login attached without a verified address is not the owner's
    user.oauth_provider = None
    user.oauth_id = None
    user.email_verified = True
    user.verification_code = None
    user.verification_code_expires_at = None
    user.verification_attempts = 0

    # Send welcome email
    if config.is_resend_configured():
        background_tasks.add_task(send_welcome_email, user.email, user.full_name or user.username)

    # 6. Auto-Login Logic (Create Session)
    user.last_login = datetime.now(timezone.utc)
    
    ua = request.headers.get("user-agent", "").lower()
    device_type = "mobile" if "mobile" in ua else "desktop"
    session = start_user_session(db, user.id, request, device_type)

    # Log verification login
    log_auth_attempt(db, user.email, "EMAIL_VERIFICATION_LOGIN", "SUCCESS", request, user_id=user.id)

    db.commit()
    # 6. Generate Tokens (Auto-Login)
    access_token = create_access_token(user.id, session.id)
    refresh_token = create_refresh_token(user.id, session.id)
    
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "user": user.to_dict()
    }

@router.post("/resend-verification", response_model=MessageResponse)
@limiter.limit("5/minute")
async def resend_verification(resend_data: ResendVerificationRequest, request: Request, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """
    Resend verification code to user.
    """
    # Find user
    user = db.query(User).filter(User.email == resend_data.email).first()
    if not user:
        # Don't reveal if email exists (security best practice)
        log_auth_attempt(db, resend_data.email, "RESEND_VERIFICATION", "FAILURE", request, reason="User not found")
        return {"message": "If an account exists with this email, a verification code has been sent."}
    
    # Check if already verified
    if user.email_verified:
        log_auth_attempt(db, resend_data.email, "RESEND_VERIFICATION", "FAILURE", request, reason="Email already verified")
        return {"message": "This email is already verified. You can log in now."}
    
    # Generate new verification code
    expire_hours = getattr(config, 'EMAIL_VERIFICATION_EXPIRE_HOURS', 1.0)
    now = datetime.now(timezone.utc)

    current_expires_at = user.verification_code_expires_at
    if current_expires_at:
        if current_expires_at.tzinfo is None:
            current_expires_at = current_expires_at.replace(tzinfo=timezone.utc)

        # The time the current code was created is (Expires - Lifetime)
        # Using timedelta to reverse check
        created_at = current_expires_at - timedelta(hours=expire_hours)

        # If the code was created less than 60 seconds ago, block the request
        if (now - created_at).total_seconds() < 60:
            log_auth_attempt(db, resend_data.email, "RESEND_VERIFICATION", "FAILURE", request, reason="Too many requests")
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Please wait 60 seconds before requesting a new code."
            )

    # Every new code allows new guesses, so the number of codes is capped as well
    issued_today = db.query(AuthLog).filter(
        AuthLog.user_id == user.id,
        AuthLog.action == "VERIFICATION_CODE_ISSUED",
        AuthLog.timestamp >= now - timedelta(hours=24)
    ).count()
    if issued_today >= MAX_RESENT_CODES_PER_DAY:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many codes requested. Please try again tomorrow."
        )
    
    verification_code = generate_verification_code()
    code_expires = datetime.now(timezone.utc) + timedelta(hours=expire_hours)
    
    user.verification_code = verification_code
    user.verification_code_expires_at = code_expires
    user.verification_attempts = 0
    db.commit()
    log_auth_attempt(db, user.email, "VERIFICATION_CODE_ISSUED", "SUCCESS", request, user_id=user.id)
    
    # Send verification email
    if config.is_resend_configured():
        log_auth_attempt(db, resend_data.email, "RESEND_VERIFICATION", "SUCCESS", request, reason="Verification code resent")
        background_tasks.add_task(send_verification_email, user.email, verification_code, user.full_name or user.username)
    else:
        log_auth_attempt(db, resend_data.email, "RESEND_VERIFICATION", "FAILURE", request, reason="Email service not configured")
        if config.DEBUG:
            print(f"DEV MODE: Resent verification code for {user.email}: {verification_code}")
    
    return {"message": "If an account exists with this email, a verification code has been sent."}

# Password Reset Endpoints
@router.post("/forgot-password", response_model=MessageResponse)
@limiter.limit("5/minute")
async def forgot_password(request_data: ForgotPasswordRequest, request: Request, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """
    Request a password reset link.
    """
    # Find user
    user = db.query(User).filter(User.email == request_data.email).first()
    
    # Always return success message (don't reveal if email exists)
    if not user or not user.password_hash:  # OAuth users can't reset password this way
        log_auth_attempt(db, request_data.email, "FORGOT_PASSWORD", "FAILURE", request, reason="User not found or no password")
        return {"message": "If an account exists with this email, a password reset link has been sent."}
    
    # Send password reset email
    reset_token = create_password_reset_token(user.id, user.email, user.password_hash)
    if config.is_resend_configured():
        background_tasks.add_task(send_password_reset_email, user.email, reset_token, user.full_name or user.username)
        log_auth_attempt(db, request_data.email, "FORGOT_PASSWORD", "SUCCESS", request, reason="Password reset email sent")
    else:
        log_auth_attempt(db, request_data.email, "FORGOT_PASSWORD", "FAILURE", request, reason="Email service not configured")
        if config.DEBUG:
            print(f"DEV MODE: Password reset email with link: {config.APP_HOST}/reset-password?token={reset_token}")

    
    return {"message": "If an account exists with this email, a password reset link has been sent."}


@router.post("/reset-password", response_model=MessageResponse)
@limiter.limit("5/minute")
async def reset_password(request_data: ResetPasswordRequest, request: Request, db: Session = Depends(get_db)):
    """
    Reset password using the token from the reset email.
    """
    # Verify token
    token_data = verify_password_reset_token(request_data.token)
    if not token_data:
        log_auth_attempt(db, "unknown", "RESET_PASSWORD", "FAILURE", request, reason="Invalid or expired reset token")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token"
        )
    
    # Find user
    user = db.query(User).filter(User.id == token_data["user_id"]).first()
    if not user or not user.password_hash:
        log_auth_attempt(db, token_data["email"], "RESET_PASSWORD", "FAILURE", request, reason="User not found or cannot reset password")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found or cannot reset password"
        )
    
    # A token is only valid for the password it was issued for
    if token_data["pwh"] != password_fingerprint(user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token"
        )

    # Update password and end all existing sessions
    user.password_hash = hash_password(request_data.new_password)
    end_all_user_sessions(db, user.id)
    db.commit()
    
    log_auth_attempt(db, user.email, "RESET_PASSWORD", "SUCCESS", request, reason="Password reset successful")
    return {"message": "Password reset successful! You can now log in with your new password."}


# OAuth Endpoints

# Carries a fresh login from the provider callback to the page, keeping tokens out of URLs
OAUTH_HANDOFF_COOKIE = "oauth_handoff"
OAUTH_HANDOFF_PATH = "/auth/oauth/session"


async def complete_oauth_login(user_info: Optional[dict], provider_name: str, db: Session, request: Request):
    """
    API clients get the tokens or the error as JSON. A browser arriving from the
    provider is sent back to the app, which fetches the tokens from /oauth/session.
    """
    from_browser = "text/html" in request.headers.get("accept", "")
    try:
        if not user_info:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Failed to get user info from {provider_name}"
            )
        result = await handle_oauth_user(user_info, db, request)
    except HTTPException as e:
        if not from_browser:
            raise
        outcome = "exists" if e.status_code == status.HTTP_409_CONFLICT else "failed"
        return RedirectResponse(f"/?oauth={outcome}", status_code=303)
    if not from_browser:
        return result
    response = RedirectResponse("/?oauth=success", status_code=303)
    response.set_cookie(
        OAUTH_HANDOFF_COOKIE, result["refresh_token"], max_age=60, path=OAUTH_HANDOFF_PATH,
        secure=config.APP_HOST.startswith("https"), httponly=True, samesite="lax"
    )
    return response


@router.post("/oauth/session", response_model=AuthResponse)
async def oauth_session(request: Request, response: Response, db: Session = Depends(get_db)):
    """Exchange the cookie set by a provider callback for tokens and clear it."""
    token = request.cookies.get(OAUTH_HANDOFF_COOKIE)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="No pending sign-in")
    response.delete_cookie(OAUTH_HANDOFF_COOKIE, path=OAUTH_HANDOFF_PATH)
    return await refresh_access_token(RefreshTokenRequest(refresh_token=token), db)
@router.get("/oauth/{provider}")
async def oauth_login(provider: str, request: Request):
    """
    Initiate OAuth login flow for Google, Facebook, or Apple.
    """
    redirect_response = await get_oauth_authorize_redirect(provider, request)
    if not redirect_response:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"OAuth provider '{provider}' not configured or invalid"
        )
    return redirect_response


@router.get("/google/callback", response_model=AuthResponse)
async def google_callback(request: Request, db: Session = Depends(get_db)):
    """Handle Google OAuth callback."""
    return await complete_oauth_login(await get_google_user_info(request), "Google", db, request)


@router.get("/facebook/callback", response_model=AuthResponse)
async def facebook_callback(request: Request, db: Session = Depends(get_db)):
    """Handle Facebook OAuth callback."""
    return await complete_oauth_login(await get_facebook_user_info(request), "Facebook", db, request)


@router.post("/apple/callback", response_model=AuthResponse)
async def apple_callback(
    request: Request,
    id_token: Optional[str] = Form(None),  # absent if the user cancelled
    state: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    """Handle Apple Sign In callback (Apple sends a form post)."""
    user_info = None
    if id_token and state:
        user_info = await get_apple_user_info(request, id_token, state)
    return await complete_oauth_login(user_info, "Apple", db, request)


async def handle_oauth_user(user_info: dict, db: Session, request: Request) -> AuthResponse:
    """
    Handle OAuth user creation or login.
    OAuth users are automatically verified.
    """
    provider = user_info['provider']
    oauth_id = user_info['oauth_id']
    email = user_info['email']
    email_verified = user_info.get('email_verified', False)
    if not oauth_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Provider sent no user id")
    
    # Try to find existing user by OAuth ID
    user = db.query(User).filter(
        User.oauth_provider == provider,
        User.oauth_id == oauth_id
    ).first()
    
    if not user:
        if not email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The provider did not share an email address"
            )
        # Try to find by email
        user = db.query(User).filter(User.email == email).first()
        if user:
            # Only an address the provider has verified proves ownership of the account
            if not email_verified:
                log_auth_attempt(db, email, f"{provider.upper()}_LOGIN", "FAILURE", request,
                                 user_id=user.id, reason="Unverified provider email")
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An account with this email already exists. Please sign in the way you registered."
                )
            if not user.email_verified:
                # Somebody created this account without proving the address:
                # their password must not keep working.
                user.password_hash = None
                user.verification_code = None
                user.verification_code_expires_at = None
                end_all_user_sessions(db, user.id)
            # Link OAuth account to existing user
            user.oauth_provider = provider
            user.oauth_id = oauth_id
            user.email_verified = True
        else:
            # Create new user
            user = User(
                id=str(uuid.uuid4()),
                email=email,
                username=None,  # The page asks for it, see choose_username
                full_name=user_info.get('name'),
                oauth_provider=provider,
                oauth_id=oauth_id,
                email_verified=email_verified
            )
            db.add(user)
    
    # Update last login
    user.last_login = datetime.now(timezone.utc)

    ua = request.headers.get("user-agent", "").lower()
    device_type = "mobile" if "mobile" in ua else "desktop"
    session = start_user_session(db, user.id, request, device_type)
    
    db.commit()
    db.refresh(user)

    # Log successful OAuth login
    log_auth_attempt(db, user.email, f"{provider.upper()}_LOGIN", "SUCCESS", request, user_id=user.id)
    
    # Generate tokens
    access_token = create_access_token(user.id, session.id)
    refresh_token = create_refresh_token(user.id, session.id)
    
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "user": user.to_dict()
    }


# User Info Endpoints
@router.get("/me")
async def get_me(current_user: User = Depends(get_required_user)):
    """Get current user's profile."""
    return current_user.to_dict()


@router.post("/username")
@limiter.limit("10/minute")
async def choose_username(data: UsernameRequest, request: Request, db: Session = Depends(get_db),
                          current_user: User = Depends(get_required_user)):
    """Set the username of an account that has none yet, as after Google or Apple sign-in."""
    username = data.username.strip()
    if not 1 <= len(username) <= MAX_USERNAME_LENGTH or not username.isprintable():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Please choose a username with 1 to {MAX_USERNAME_LENGTH} characters")
    if current_user.username:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This account already has a username")
    taken = HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Username already taken")
    if db.query(User.id).filter(User.username == username).first():
        raise taken
    user = db.get(User, current_user.id)
    user.username = username
    try:
        db.commit()
    except IntegrityError:  # somebody else took it in the meantime
        db.rollback()
        raise taken
    return user.to_dict()


@router.get("/check")
async def check_auth(current_user: Optional[User] = Depends(get_current_user)):
    """Check if user is authenticated (optional dependency)."""
    if current_user:
        return {
            "authenticated": True,
            "user": current_user.to_dict()
        }
    return {"authenticated": False}