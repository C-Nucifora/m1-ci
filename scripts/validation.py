"""Input errors safe to display without disclosing project contents."""


class Invalid(Exception):
    """A suite, reference or evaluator error safe to print in CI."""


def require(condition, message):
    if not condition:
        raise Invalid(message)
