import os
from pathlib import Path
import environ
from datetime import timedelta

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent


# Load environment variables
env = environ.Env()
env.read_env(str(BASE_DIR / '.env'))

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = env('SECRET_KEY')

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env.bool('DEBUG', default=False)

# Real hostnames only (SEC-08). Override with the ALLOWED_HOSTS env var (comma-separated) when the
# domains change. ".railway.app" covers the API's public host and Railway's health check.
ALLOWED_HOSTS = env.list('ALLOWED_HOSTS', default=[
    '.up.railway.app',
    '.railway.app',
    'handworkexpert.com',
    '.handworkexpert.com',
    'localhost',
    '127.0.0.1',
])

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'channels',
    'main',
    'services',
    'rest_framework',
    'rest_framework_simplejwt',
    # Lets sign-out revoke a refresh token (POST /api/token/blacklist/)
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',
    'chat',
    'contact',
    'support',
    'referrals',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'main.middleware.custom_response_middleware.CustomResponseMiddleware',
]

ROOT_URLCONF = 'setup.urls'

# JWT Configuration
SIMPLE_JWT = {
    # Short-lived access token; clients refresh it silently with the refresh token
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=15),
    # Someone away for longer than this signs in again
    'REFRESH_TOKEN_LIFETIME': timedelta(days=1),
    # Each refresh returns a new refresh token, so an active session keeps going.
    # The old one isn't blacklisted: two browser tabs (or the mobile app) refreshing at once would sign each other out.
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': False,
    'TOKEN_OBTAIN_SERIALIZER': 'main.serializers.auth_serializer.MyTokenObtainPairSerializer',
    # Record each sign-in, so staff pages can show when someone last signed in
    'UPDATE_LAST_LOGIN': True,
}

# REST Framework Configuration
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        # Also reads which side of the account the token is for (main/sides.py)
        'main.authentication.SideJWTAuthentication',
    ),
    # Serve JSON only (SEC-08): the HTML browsable API is kept for local development only
    'DEFAULT_RENDERER_CLASSES': (
        ['rest_framework.renderers.JSONRenderer', 'rest_framework.renderers.BrowsableAPIRenderer']
        if DEBUG else
        ['rest_framework.renderers.JSONRenderer']
    ),
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '1000/day',
        'user': '2000/day',
        # The website's public contact and newsletter forms, per visitor
        'contact': '10/hour',
        # Slows bulk account-exists probing at sign-up (SEC-06), per visitor
        'signup': '20/hour',
    },
}

# Storage Configuration: DigitalOcean Spaces (see main/storage.py); same variables as the other ATOD projects
SPACES_KEY = env('SPACES_KEY', default='')
SPACES_SECRET = env('SPACES_SECRET', default='')
SPACES_BUCKET = env('SPACES_BUCKET', default='')
# `or`: a blank variable in .env must still fall back to the default
SPACES_REGION = env('SPACES_REGION', default='') or 'lon1'
SPACES_ENDPOINT = env('SPACES_ENDPOINT', default='') or f'https://{SPACES_REGION}.digitaloceanspaces.com'
# Every file lives under this prefix, so projects sharing the bucket never mix files
SPACES_PREFIX = (env('SPACES_PREFIX', default='') or 'handwork-expert/').strip('/')
# Lifetime of signed URLs for private files (ID documents)
PRIVATE_MEDIA_URL_EXPIRE = 15 * 60

STORAGES = {
    'default': {
        'BACKEND': 'main.storage.PublicSpacesStorage',
    },
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage',
    },
}

# Blank values pass env() but make every upload fail
_missing_spaces = [name for name in ('SPACES_KEY', 'SPACES_SECRET', 'SPACES_BUCKET') if not globals()[name].strip()]
if _missing_spaces:
    import warnings
    warnings.warn(f"DigitalOcean Spaces is not configured ({', '.join(_missing_spaces)} empty): file uploads will fail.")

AUTHENTICATION_BACKENDS = [
    'django.contrib.auth.backends.ModelBackend',
]

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'setup.wsgi.application'
ASGI_APPLICATION = 'setup.asgi.application'

# Database
DATABASES = {
    'default': env.db(),
}

CHANNEL_LAYERS = {
    'default': {
        'BACKEND': 'channels_redis.core.RedisChannelLayer',
        'CONFIG': {
            "hosts": [env('REDIS_URL')],
            # the Redis instance is shared with other projects; keep our keys apart
            "prefix": "handwork",
        },
    },
}

# CHANNEL_LAYERS = {
#     'default': {
#         'BACKEND': 'channels.layers.InMemoryChannelLayer',
#     },
# }

# CORS Configuration (SEC-04): only the real front-ends, not every origin.
# Override with the CORS_ALLOWED_ORIGINS env var (comma-separated) to add preview/other deployments.
# localhost is included because the dev front-end runs against this (production) API; Bearer-token auth
# means a localhost page still can't act for another user. Drop it once local dev uses a local API.
CORS_ALLOWED_ORIGINS = env.list('CORS_ALLOWED_ORIGINS', default=[
    "https://handworkexpert.vercel.app",
    "https://handworkexpert.com",
    "https://www.handworkexpert.com",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
])
# Bearer tokens travel in the Authorization header, not cookies, so credentialed CORS stays off.
CORS_ALLOW_CREDENTIALS = False

CSRF_TRUSTED_ORIGINS = env.list('CSRF_TRUSTED_ORIGINS', default=[
    "https://atodapi.up.railway.app",
])

# Railway terminates TLS at its proxy; trust its header so request.is_secure() is right
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

CORS_ALLOW_METHODS = [
    'DELETE',
    'GET',
    'OPTIONS',
    'PATCH',
    'POST',
    'PUT',
]

# Shared key the website sends in the Authorization header (contact app)
API_KEY = env('API_KEY', default='')
JOSE_ALGORITHM = env('JOSE_ALGORITHM', default='HS256')

# Replace the hardcoded keys with:
PAYSTACK_SECRET_KEY = env('PAYSTACK_SECRET_KEY')

BASE_URL = env('BASE_URL', default='http://127.0.0.1:8000')

CORS_ALLOW_HEADERS = [
    'accept',
    'accept-encoding',
    'authorization',
    'content-type',
    'dnt',
    'origin',
    'user-agent',
    'x-csrftoken',
    'x-requested-with',
]

# One login with a customer side, an artisan side, or both (main/sides.py). Off: everyone has only the side they
# joined with. DUAL_ACCOUNTS_EMAILS (comma-separated) turns it on for test accounts while it's off for everyone else.
DUAL_ACCOUNTS_ENABLED = env.bool('DUAL_ACCOUNTS_ENABLED', default=False)
DUAL_ACCOUNTS_EMAILS = env.list('DUAL_ACCOUNTS_EMAILS', default=[])

# Password Validation
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

# Static and Media Files
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# File Upload Limits
DATA_UPLOAD_MAX_MEMORY_SIZE = 5242880  # 5MB
FILE_UPLOAD_MAX_MEMORY_SIZE = 5242880  # 5MB

# Custom User Model
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
AUTH_USER_MODEL = 'main.User'


# Email: Resend's HTTP API (main/emails.py). The SMTP password used before was the Resend API key,
# so it's still accepted until RESEND_API_KEY is set.
EMAIL_BACKEND = env('EMAIL_BACKEND', default='main.emails.ResendEmailBackend')
RESEND_API_KEY = env('RESEND_API_KEY', default=env('EMAIL_HOST_PASSWORD', default=''))
# Send from a background thread so requests don't wait on Resend (off in tests)
EMAIL_IN_BACKGROUND = env.bool('EMAIL_IN_BACKGROUND', default=True)
DEFAULT_FROM_EMAIL = env('DEFAULT_FROM_EMAIL', default='support@handworkexpert.com')
# Sent to new staff in their welcome email
ADMIN_LOGIN_URL = env('ADMIN_LOGIN_URL', default='https://handworkexpert.vercel.app/admin/login')
# The website's inbox: contact-form messages are emailed here, with Reply-To set to the visitor
CONTACT_FORM_EMAIL = env('CONTACT_FORM_EMAIL', default=DEFAULT_FROM_EMAIL)


CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache_table",
    }
}

# Logs go to stdout only: Railway collects and keeps them (the container's disk is wiped on every deploy)
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'simple': {
            'format': '{levelname} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'level': 'INFO',
            'class': 'logging.StreamHandler',
            'formatter': 'simple',
        },
    },
    'loggers': {
        'main': {
            'handlers': ['console'],
            'level': 'DEBUG',
            'propagate': True,
        },
        'services': {
            'handlers': ['console'],
            'level': 'DEBUG',
            'propagate': True,
        },
        'django.request': {
            'handlers': ['console'],
            'level': 'ERROR',
            'propagate': False,
        },
        'django.server': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}

