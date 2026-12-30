from functools import wraps

from utils.log_sanitizer import LogSanitizer


def decorator_request_logger(logger):
    def decorator(func):
        @wraps(func)
        def wrapper(request, *args, **kwargs):
            try:
                response = func(request, *args, **kwargs)
            except Exception as error:
                logger.error("%s failed: %s", func.__name__, LogSanitizer.get_safe_error_message(error))
                raise

            status = getattr(response, "status_code", None)
            if type(status) is int and 100 <= status <= 599:
                logger.info("%s returned status=%d", func.__name__, status)
            return response

        return wrapper

    return decorator


def decorator_default_logger(logger):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            logger.info("Calling %s", func.__name__)
            try:
                return func(*args, **kwargs)
            except Exception as error:
                logger.error("%s failed: %s", func.__name__, LogSanitizer.get_safe_error_message(error))
                raise

        return wrapper

    return decorator
