"""MaintiDoc : assistant multimodal et agentique de maintenance."""

__version__ = "1.0.0"


def use_system_certificates() -> None:
    """Fait confiance aux certificats du système (antivirus ou proxy qui inspecte le TLS).

    La vérification TLS reste active : seul le magasin de certificats change.
    """
    try:
        import truststore

        truststore.inject_into_ssl()
    except ImportError:  # pragma: no cover - dépendance normalement présente
        pass
