from setup.settings import *  # noqa
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
EMAIL_IN_BACKGROUND = False
