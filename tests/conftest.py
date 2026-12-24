"""No test may take the computer down: a process that asks for more than this gets a MemoryError and fails alone."""
import resource

LIMIT = 8 << 30
soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
if hard == resource.RLIM_INFINITY or hard > LIMIT:
    resource.setrlimit(resource.RLIMIT_DATA, (LIMIT, hard))
