__version__ = "0.3.2"

# Existing scripts import dcsd submodules directly. Attach only a complete delivery.
from .policy import PolicyError, runtime_directory

try:
    __path__.append(str(runtime_directory()))
except PolicyError:
    pass  # The launcher displays the installation instructions before opening the app.
