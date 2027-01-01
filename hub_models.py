"""Modelos do Hub de Integrações. Tabelas novas; ml_conexoes permanece no primeiro corte."""
from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.sql import func

from db import Base


class IntegrationAccount(Base):
    __tablename__ = "integration_accounts"
    __table_args__ = (
        UniqueConstraint("provider", "external_account_id", name="uq_integration_accounts_provider_ext"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    provider = Column(Text, nullable=False)
    external_account_id = Column(Text, nullable=False)
    nickname = Column(Text, nullable=True)
    status = Column(Text, nullable=False, server_default=text("'conectado'"))
    origem_sub_base = Column(Text, nullable=True)
    last_sync_at = Column(DateTime(timezone=False), nullable=True)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class IntegrationCredential(Base):
    __tablename__ = "integration_credentials"
    __table_args__ = (
        UniqueConstraint("account_id", "auth_type", name="uq_integration_credentials_account_auth"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    account_id = Column(BigInteger, ForeignKey("integration_accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    auth_type = Column(Text, nullable=False, server_default=text("'oauth'"))
    access_token_enc = Column(Text, nullable=False, server_default=text("''"))
    refresh_token_enc = Column(Text, nullable=False, server_default=text("''"))
    expires_at = Column(DateTime(timezone=False), nullable=True)
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class IntegrationCommercialLink(Base):
    __tablename__ = "integration_commercial_links"
    __table_args__ = (
        UniqueConstraint("account_id", "sub_base", name="uq_integration_links_account_sub_base"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    account_id = Column(BigInteger, ForeignKey("integration_accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    sub_base = Column(Text, nullable=False, index=True)
    id_base = Column(BigInteger, nullable=True, index=True)
    status = Column(Text, nullable=False, server_default=text("'ativo'"))
    origem = Column(Text, nullable=False, server_default=text("'oauth'"))
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class IntegrationCoverageRange(Base):
    __tablename__ = "integration_coverage_ranges"
    __table_args__ = (
        Index("ix_integration_coverage_account_ativo", "account_id", "ativo"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    account_id = Column(BigInteger, ForeignKey("integration_accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    link_id = Column(BigInteger, ForeignKey("integration_commercial_links.id", ondelete="CASCADE"), nullable=False, index=True)
    cep_inicio = Column(Text, nullable=False)
    cep_fim = Column(Text, nullable=False)
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class IntegrationAuthEvent(Base):
    __tablename__ = "integration_auth_events"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    account_id = Column(BigInteger, ForeignKey("integration_accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    sub_base = Column(Text, nullable=True)
    evento = Column(Text, nullable=False)
    detalhe = Column(Text, nullable=True)
    user_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class IntegrationCoverageEvent(Base):
    __tablename__ = "integration_coverage_events"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    account_id = Column(BigInteger, nullable=False, index=True)
    link_id = Column(BigInteger, nullable=True)
    sub_base = Column(Text, nullable=True)
    evento = Column(Text, nullable=False)
    detalhe = Column(Text, nullable=True)
    user_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class HubShipment(Base):
    __tablename__ = "hub_shipments"
    __table_args__ = (
        UniqueConstraint("provider", "account_id", "external_shipment_id", name="uq_hub_shipments_provider_account_ext"),
        Index("ix_hub_shipments_tracking", "tracking_code"),
        Index("ix_hub_shipments_distribution", "distribution_status"),
        Index("ix_hub_shipments_owner", "owner_sub_base"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    provider = Column(Text, nullable=False)
    account_id = Column(BigInteger, ForeignKey("integration_accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    external_shipment_id = Column(Text, nullable=False)
    external_order_id = Column(Text, nullable=True)
    tracking_code = Column(Text, nullable=True)
    dest_cep = Column(Text, nullable=True)
    dest_endereco = Column(Text, nullable=True)
    status_externo = Column(Text, nullable=True)
    distribution_status = Column(Text, nullable=False, server_default=text("'pending_coverage'"))
    owner_sub_base = Column(Text, nullable=True)
    id_saida = Column(BigInteger, nullable=True, index=True)
    payload_minimo = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class HubScanAudit(Base):
    __tablename__ = "hub_scan_audit"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=True, index=True)
    codigo = Column(Text, nullable=True)
    motivo = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class HubSubBaseVinculo(Base):
    """Vínculo da transportadora com outro Owner ROTEVO (coletora) para transferência."""

    __tablename__ = "hub_sub_base_vinculos"
    __table_args__ = (
        UniqueConstraint("token", name="uq_hub_sub_base_vinculos_token"),
        Index("ix_hub_sub_base_vinculos_origem", "origem_sub_base"),
        Index("ix_hub_sub_base_vinculos_dest", "dest_sub_base"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    origem_sub_base = Column(Text, nullable=False)
    id_base = Column(BigInteger, nullable=True)
    nome = Column(Text, nullable=False)
    dest_sub_base = Column(Text, nullable=True)
    token = Column(Text, nullable=False)
    status = Column(Text, nullable=False, server_default=text("'pendente'"))
    cep_inicio = Column(Text, nullable=True)
    cep_fim = Column(Text, nullable=True)
    created_by_user_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    accepted_at = Column(DateTime(timezone=False), nullable=True)

