"""lib_amazon_api: a typed client for the whole Amazon Selling Partner API.

The generated clients live in :mod:`lib_amazon_api.apis`, the transport they talk through is
built by :func:`lib_amazon_api.composition.create_transport`. The package root itself exports
only :func:`print_info`, the metadata block the ``info`` command prints.
"""

from __future__ import annotations

from .__init__conf__ import print_info

__all__ = [
    "print_info",
]
