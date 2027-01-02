from __future__ import annotations

from sqlalchemy import (
    Column,
    BigInteger,
    Integer,
    String,
    Text,
    Numeric,
    Date,
    DateTime,
    Boolean,
    JSON,
    text,
    UniqueConstraint,
    ForeignKey,
    Index,
)
from sqlalchemy.sql import func

from db import Base
from sqlalchemy import event
from sqlalchemy.orm import Session, relationship


# ==========================
# Tabela: users
# ==========================
class User(Base):
    __tablename__ = "users"

    id = Column(BigInteger, primary_key=True)

    # credenciais/identificação
    email = Column(Text, nullable=True)             # e-mail opcional; login por username/contato
    password_hash = Column(Text, nullable=False)    # SENHA HASH (única senha usada no sistema)
    username = Column(Text, nullable=False)         # pode ser o mesmo do "username_entregador"
    contato = Column(Text, nullable=False)          # telefone/celular

    # dados adicionais
    nome = Column(Text, nullable=True)
    sobrenome = Column(Text, nullable=True)
    data_nascimento = Column(Date, nullable=True)

    # status geral do usuário
    status = Column(Boolean, nullable=False, server_default=text("true"))

    # política de senha
    must_change_password = Column(Boolean, nullable=False, server_default=text("true"))

    # escopo/base
    sub_base = Column(Text, nullable=True)

    # PERFIL DE COLETADOR (NOVO)
    coletador = Column(Boolean, nullable=False, server_default=text("false"))
    username_entregador = Column(Text, nullable=True)  # espelha o username do entregador quando aplicável
    role = Column(Integer, nullable=False, server_default="2")

    motoboy = relationship(
        "Motoboy",
        uselist=False,
        back_populates="user",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return (
            f"<User id={self.id} email={self.email!r} username={self.username!r} "
            f"coletador={self.coletador} sub_base={self.sub_base!r}>"
        )


# ==========================
# Tabela: owner
# ==========================
class Owner(Base):
    __tablename__ = "owner"

    id_owner = Column(BigInteger, primary_key=True)
    email = Column(Text, nullable=False, server_default=text("''::text"))
    username = Column(Text, nullable=False)
    valor = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    sub_base = Column(Text, nullable=True)
    contato = Column(Text, nullable=True)

    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    ignorar_coleta = Column(Boolean, nullable=False, server_default=text("false"))
    modo_operacao = Column(Text, nullable=True, server_default=text("'codigo'"))
    # Flag para owners de teste (não considerados em dashboards/admin)
    teste = Column(Boolean, nullable=False, server_default=text("false"))
    # Tipo: "base" (Seller) ou "subbase" (Base) — afeta labels no menu e páginas
    tipo_owner = Column(Text, nullable=False, server_default=text("'subbase'"))
    # bases | sellers | ambos. Owner tipo base fica travado em sellers.
    clientes_modo = Column(Text, nullable=False, server_default=text("'bases'"))
    # Nome institucional para relatórios (ex.: razão social / "Emitido por")
    nome_fantasia = Column(Text, nullable=True)
    # Data de criação da conta / início da parceria. Nulo no legado até o root informar.
    criado_em = Column(Date, nullable=True)
    # Permite motoboy devolver pacotes à sub_base pelo app (com foto)
    devolucao_sub_base_habilitada = Column(Boolean, nullable=False, server_default=text("false"))
    # Saída só após Registrar Entrada (status NA_BASE)
    entrada_obrigatoria_habilitada = Column(Boolean, nullable=False, server_default=text("false"))
    # Conferência de saída após Começar Entrega
    conferencia_saida_habilitada = Column(Boolean, nullable=False, server_default=text("false"))
    # Fluxo PRD-012: leitura por sessão e confirmação real pelo motoboy.
    # A flag entra nos claims e incrementa claims_version quando muda.
    confirmacao_saida_sessoes_habilitada = Column(Boolean, nullable=False, server_default=text("false"))
    # Transferência entre motoboys: exigir aceite do origem. Padrão desligado (imediata).
    transferencia_aceite_origem_habilitada = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Com coleta ativa: true = impede saída sem coleta; false = avisa e permite registrar
    bloquear_saida_sem_coleta = Column(Boolean, nullable=False, server_default=text("false"))
    # Com coleta e entrada ativas: entrada só de pacote coletado; saída não pula a entrada.
    exigir_coleta_antes_da_entrada = Column(Boolean, nullable=False, server_default=text("false"))
    # Defaults Motoboy (Políticas gerais) — novos cadastros
    default_pode_realizar_coleta = Column(Boolean, nullable=False, server_default=text("false"))
    default_pode_realizar_entrada = Column(Boolean, nullable=False, server_default=text("false"))
    default_pode_ler_saida = Column(Boolean, nullable=False, server_default=text("true"))
    default_pode_digitar_codigo_manual = Column(Boolean, nullable=False, server_default=text("false"))
    default_pode_lancar_avulso = Column(Boolean, nullable=False, server_default=text("true"))
    default_pode_criar_avulso_coleta = Column(Boolean, nullable=False, server_default=text("true"))
    # Preset oficial: avulso na saída off; coleta + foto on.
    default_pode_criar_avulso_saida = Column(Boolean, nullable=False, server_default=text("false"))
    default_avulso_exige_foto = Column(Boolean, nullable=False, server_default=text("true"))
    # Identidade visual das etiquetas de envio próprio
    logo_object_key = Column(Text, nullable=True)
    logo_filename = Column(Text, nullable=True)
    logo_content_type = Column(Text, nullable=True)
    logo_updated_at = Column(DateTime(timezone=False), nullable=True)
    slogan = Column(Text, nullable=True)
    etiqueta_limite_diario_default = Column(Integer, nullable=False, server_default=text("50"))
    etiqueta_expiracao_dias = Column(Integer, nullable=False, server_default=text("30"))
    # PIX a receber impresso no fechamento de coletas quando a base não tem chave própria
    pix_receber = Column(Text, nullable=True)
    # cpf | cnpj | telefone | email | aleatoria. Nulo em chave antiga, sem tipo.
    pix_receber_tipo = Column(Text, nullable=True)
    # n = vários coletores sem restrição; um = um por vez (409 + Ajudar)
    coleta_participantes_modo = Column(Text, nullable=False, server_default=text("'n'"))
    # Transportadora pode ver que a coletora entregou com comprovante. Padrão desligada.
    ver_prova_entrega_coletora = Column(Boolean, nullable=False, server_default=text("false"))

    def __repr__(self) -> str:
        return f"<Owner id_owner={self.id_owner} username={self.username!r} ativo={self.ativo}>"


# ==========================
# Tabela: base_seller_dados (CNPJ/endereço do Seller/Base por owner)
# ==========================
class BaseSellerDados(Base):
    __tablename__ = "base_seller_dados"

    id_seller = Column(BigInteger, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, ForeignKey("owner.id_owner", ondelete="CASCADE"), nullable=False)
    base_id = Column(BigInteger, ForeignKey("base.id_base", ondelete="CASCADE"), nullable=True)

    cnpj = Column(Text, nullable=True)
    rua = Column(Text, nullable=True)
    numero = Column(Text, nullable=True)
    complemento = Column(Text, nullable=True)
    bairro = Column(Text, nullable=True)
    cidade = Column(Text, nullable=True)
    estado = Column(Text, nullable=True)
    cep = Column(Text, nullable=True)
    chave_pix = Column(Text, nullable=True)
    # cpf | cnpj | telefone | email | aleatoria. Nulo em chave antiga, sem tipo.
    chave_pix_tipo = Column(Text, nullable=True)

    owner = relationship("Owner", backref="seller_dados")
    base = relationship("BasePreco", backref="seller_dados", uselist=False)

    def __repr__(self) -> str:
        return (
            f"<BaseSellerDados id_seller={self.id_seller} "
            f"owner_id={self.owner_id} base_id={self.base_id} cnpj={self.cnpj!r}>"
        )


# ==========================
# Tabela: motoboys
# ==========================
class Motoboy(Base):
    __tablename__ = "motoboys"

    id_motoboy = Column(BigInteger, primary_key=True, index=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)

    sub_base = Column(Text)
    documento = Column(Text)
    cnpj = Column(Text)
    chave_pix = Column(Text)

    rua = Column(Text, nullable=False)
    numero = Column(Text, nullable=False)
    complemento = Column(Text)
    bairro = Column(Text, nullable=False)
    cidade = Column(Text, nullable=False)
    estado = Column(Text)
    cep = Column(Text, nullable=False)

    ativo = Column(Boolean, default=True)
    data_cadastro = Column(Date)

    pode_ler_coleta = Column(Boolean, default=False, nullable=False)
    # Permissão canônica para participar de coleta por leitura e/ou manual.
    # pode_ler_coleta é mantido por compatibilidade com clientes antigos.
    pode_realizar_coleta = Column(Boolean, default=False, nullable=False, server_default=text("false"))
    # Registrar entrada no app; só vale com owner.entrada_obrigatoria_habilitada
    pode_realizar_entrada = Column(Boolean, default=False, nullable=False, server_default=text("false"))
    pode_ler_saida = Column(Boolean, default=True, nullable=False)
    pode_digitar_codigo_manual = Column(Boolean, default=True, nullable=False)
    pode_lancar_avulso = Column(Boolean, default=True, nullable=False)
    pode_criar_avulso_coleta = Column(Boolean, default=True, nullable=False, server_default=text("true"))
    # Alinhado ao preset de políticas (avulso saída off por padrão).
    pode_criar_avulso_saida = Column(Boolean, default=False, nullable=False, server_default=text("false"))
    avulso_exige_foto = Column(Boolean, default=False, nullable=False)
    claims_version = Column(Integer, nullable=False, server_default=text("0"))

    user = relationship("User", back_populates="motoboy")
    sub_bases = relationship("MotoboySubBase", back_populates="motoboy", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<Motoboy id_motoboy={self.id_motoboy} user_id={self.user_id}>"


# ==========================
# Tabela: motoboy_sub_base
# ==========================
class MotoboySubBase(Base):
    __tablename__ = "motoboy_sub_base"

    id = Column(BigInteger, primary_key=True, index=True, autoincrement=True)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=False)
    ativo = Column(Boolean, default=True)

    motoboy = relationship("Motoboy", back_populates="sub_bases")

    def __repr__(self) -> str:
        return f"<MotoboySubBase id={self.id} motoboy_id={self.motoboy_id} sub_base={self.sub_base!r}>"


# ==========================
# Tabela: motoboy_convite (PRD-004)
# ==========================
class MotoboyConvite(Base):
    __tablename__ = "motoboy_convite"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    token = Column(Text, nullable=False, unique=True)
    criado_por_user_id = Column(BigInteger, nullable=True)
    expira_em = Column(DateTime(timezone=False), nullable=False)
    limite_usos = Column(Integer, nullable=True)
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class MotoboyCadastroConvite(Base):
    __tablename__ = "motoboy_cadastro_convite"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    convite_id = Column(BigInteger, ForeignKey("motoboy_convite.id", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=False)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    ip_origem = Column(Text, nullable=True)
    aceite_privacidade_em = Column(DateTime(timezone=False), nullable=False)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class SellerConvite(Base):
    __tablename__ = "seller_convite"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    token = Column(Text, nullable=False, unique=True)
    tipo = Column(Text, nullable=False)  # seller | autocadastro
    id_base = Column(BigInteger, ForeignKey("base.id_base", ondelete="CASCADE"), nullable=True)
    oauth_state = Column(Text, nullable=True)
    criado_por_user_id = Column(BigInteger, nullable=True)
    expira_em = Column(DateTime(timezone=False), nullable=False)
    limite_usos = Column(Integer, nullable=True)
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class SellerConviteUso(Base):
    __tablename__ = "seller_convite_uso"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    convite_id = Column(BigInteger, ForeignKey("seller_convite.id", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=False)
    id_base = Column(BigInteger, ForeignKey("base.id_base", ondelete="SET NULL"), nullable=True)
    uso_token = Column(Text, nullable=True)
    oauth_state = Column(Text, nullable=True)
    retorno_origem = Column(Text, nullable=True)
    ip_origem = Column(Text, nullable=True)
    aceite_privacidade_em = Column(DateTime(timezone=False), nullable=False)
    cobertura_confirmada_em = Column(DateTime(timezone=False), nullable=True)
    ml_autorizado = Column(Boolean, nullable=False, server_default=text("false"))
    shopee_autorizado = Column(Boolean, nullable=False, server_default=text("false"))
    portal_criado = Column(Boolean, nullable=False, server_default=text("false"))
    cadastro_em = Column(DateTime(timezone=False), nullable=True)
    dados_pulado = Column(Boolean, nullable=False, server_default=text("false"))
    portal_pulado = Column(Boolean, nullable=False, server_default=text("false"))
    cep_informado = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class CoberturaMapaRegiao(Base):
    __tablename__ = "cobertura_mapa_regiao"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    codigo = Column(Text, nullable=False, unique=True)
    nome = Column(Text, nullable=False)
    municipio = Column(Text, nullable=False)
    grupo = Column(Text, nullable=False)
    prefixos = Column(Text, nullable=False)  # prefixos de CEP separados por vírgula
    svg_x = Column(Integer, nullable=False, server_default=text("0"))
    svg_y = Column(Integer, nullable=False, server_default=text("0"))
    svg_w = Column(Integer, nullable=False, server_default=text("40"))
    svg_h = Column(Integer, nullable=False, server_default=text("28"))
    ativo = Column(Boolean, nullable=False, server_default=text("true"))


# ==========================
# Tabela: coletas
# ==========================
class Coleta(Base):
    __tablename__ = "coletas"

    id_coleta = Column(BigInteger, primary_key=True, autoincrement=True)

    timestamp = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    sub_base = Column(Text, nullable=True)
    base = Column(Text, nullable=True)
    username_entregador = Column(Text, nullable=True)

    shopee = Column(Integer, nullable=False, server_default=text("0"))
    mercado_livre = Column(Integer, nullable=False, server_default=text("0"))
    avulso = Column(Integer, nullable=False, server_default=text("0"))
    pacotes_g = Column(Integer, nullable=False, server_default=text("0"))  # quantidade de pacotes grandes na coleta
    g_shopee = Column(Integer, nullable=False, server_default=text("0"))  # pacotes G da coleta manual por serviço
    g_ml = Column(Integer, nullable=False, server_default=text("0"))
    g_avulso = Column(Integer, nullable=False, server_default=text("0"))
    g_categorias = Column(JSON, nullable=True)  # {"<categoria_id>": {"shopee": n, "ml": n, "avulso": n}}

    valor_total = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    origem = Column(Text, nullable=False, server_default=text("'codigo'"))
    execucao_id = Column(BigInteger, ForeignKey("coleta_execucoes.id_execucao", ondelete="SET NULL"), nullable=True)
    participante_id = Column(BigInteger, ForeignKey("coleta_execucao_participantes.id_participante", ondelete="SET NULL"), nullable=True)

    saidas = relationship("Saida", back_populates="coleta")

    def __repr__(self) -> str:
        return (
            f"<Coleta id_coleta={self.id_coleta} "
            f"sub_base={self.sub_base!r} username_entregador={self.username_entregador!r}>"
        )


# ==========================
# Execução operacional de coleta por base/dia
# ==========================
class ColetaExecucao(Base):
    __tablename__ = "coleta_execucoes"
    __table_args__ = (
        UniqueConstraint("sub_base", "base_id", "data_operacao", name="uq_coleta_execucao_base_dia"),
    )

    id_execucao = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    base_id = Column(BigInteger, ForeignKey("base.id_base", ondelete="RESTRICT"), nullable=False)
    data_operacao = Column(Date, nullable=False)
    modo = Column(Text, nullable=False)  # codigo | coleta_manual | ambos
    status = Column(Text, nullable=False, server_default=text("'coletado'"))  # em_coleta | coletado | sem_volume
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    atualizado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    base_ref = relationship("BasePreco")
    participantes = relationship(
        "ColetaExecucaoParticipante",
        back_populates="execucao",
        cascade="all, delete-orphan",
    )


class ColetaExecucaoParticipante(Base):
    __tablename__ = "coleta_execucao_participantes"
    __table_args__ = (
        UniqueConstraint("execucao_id", "user_id", name="uq_coleta_participante_usuario"),
        UniqueConstraint("sub_base", "client_request_id", name="uq_coleta_participante_request"),
    )

    id_participante = Column(BigInteger, primary_key=True, autoincrement=True)
    execucao_id = Column(
        BigInteger,
        ForeignKey("coleta_execucoes.id_execucao", ondelete="CASCADE"),
        nullable=False,
    )
    sub_base = Column(Text, nullable=False)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="SET NULL"), nullable=True)
    username = Column(Text, nullable=False)
    shopee = Column(Integer, nullable=False, server_default=text("0"))
    mercado_livre = Column(Integer, nullable=False, server_default=text("0"))
    avulso = Column(Integer, nullable=False, server_default=text("0"))
    pacotes_g = Column(Integer, nullable=False, server_default=text("0"))
    g_shopee = Column(Integer, nullable=False, server_default=text("0"))
    g_ml = Column(Integer, nullable=False, server_default=text("0"))
    g_avulso = Column(Integer, nullable=False, server_default=text("0"))
    g_categorias = Column(JSON, nullable=True)
    sem_volume = Column(Boolean, nullable=False, server_default=text("false"))
    status = Column(Text, nullable=False, server_default=text("'finalizado'"))  # em_coleta | finalizado
    client_request_id = Column(Text, nullable=True)
    versao = Column(Integer, nullable=False, server_default=text("1"))
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    atualizado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    atualizado_por_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)

    execucao = relationship("ColetaExecucao", back_populates="participantes")
    usuario = relationship("User", foreign_keys=[user_id])


class ColetaCalendarioExcecao(Base):
    __tablename__ = "coleta_calendario_excecoes"

    id_excecao = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    base_id = Column(BigInteger, ForeignKey("base.id_base", ondelete="CASCADE"), nullable=True)
    data = Column(Date, nullable=False)
    tipo = Column(Text, nullable=False)  # FERIADO | SEM_COLETA | COLETA_EXTRA | JUSTIFICADO
    motivo = Column(Text, nullable=False)
    criado_por_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    atualizado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class ColetaLeituraRemocao(Base):
    """Auditoria de remoção de leitura de coleta (saída apagada após o registro)."""

    __tablename__ = "coleta_leitura_remocoes"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    base_id = Column(BigInteger, nullable=True)
    base = Column(Text, nullable=False)
    data_operacao = Column(Date, nullable=False)
    id_saida = Column(BigInteger, nullable=False)
    codigo = Column(Text, nullable=False)
    servico = Column(Text, nullable=True)
    operador_user_id = Column(BigInteger, nullable=True)
    operador_username = Column(Text, nullable=True)
    removido_por_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    removido_por_username = Column(Text, nullable=False)
    motivo = Column(Text, nullable=True)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class LeituraRemocao(Base):
    """Auditoria de remoção de leitura (entrada/saída) quando a saída é apagada."""

    __tablename__ = "leitura_remocoes"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    fluxo = Column(Text, nullable=False)
    id_saida = Column(BigInteger, nullable=False)
    codigo = Column(Text, nullable=False)
    servico = Column(Text, nullable=True)
    base = Column(Text, nullable=True)
    data_operacao = Column(Date, nullable=True)
    motoboy_id = Column(BigInteger, nullable=True)
    operador_user_id = Column(BigInteger, nullable=True)
    operador_username = Column(Text, nullable=True)
    removido_por_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    removido_por_username = Column(Text, nullable=False)
    efeito = Column(Text, nullable=False)
    motivo = Column(Text, nullable=True)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


# ==========================
# Tabela: base (preços por base/sub_base)
# ==========================
class BasePreco(Base):
    __tablename__ = "base"

    id_base = Column(BigInteger, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    base = Column(Text, nullable=True)
    sub_base = Column(Text, nullable=True)
    username = Column(Text, nullable=True)

    shopee = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    ml = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    avulso = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    ativo = Column(Boolean, nullable=False, server_default=text("false"))
    # ISO-8601: segunda=1 ... domingo=7. O preset inicial é segunda a sábado,
    # mas só passa a bloquear alertas/fechamentos após confirmação do admin.
    dias_coleta = Column(JSON, nullable=False, server_default=text("'[1,2,3,4,5,6]'::json"))
    agenda_coleta_confirmada = Column(Boolean, nullable=False, server_default=text("false"))
    # semanal | quinzenal | mensal. Nulo = Nenhum, sem validação de ciclo no fechamento.
    periodo_fechamento = Column(Text, nullable=True)
    etiqueta_limite_diario = Column(Integer, nullable=True)
    # Modo Ambos: base sem autenticação que também recebe pedidos para entregar.
    entrega_pedidos = Column(Boolean, nullable=False, server_default=text("false"))
    # Marca persistente de seller para a cobrança do owner.
    cobranca_seller = Column(Boolean, nullable=False, server_default=text("false"))

    def __repr__(self) -> str:
        return f"<BasePreco id_base={self.id_base} sub_base={self.sub_base!r} username={self.username!r}>"


# ==========================
# Tabela: base_preco_pagar (exceção de preço a pagar da base que entrega)
# ==========================
class BasePrecoPagar(Base):
    __tablename__ = "base_preco_pagar"

    id_base = Column(BigInteger, ForeignKey("base.id_base", ondelete="CASCADE"), primary_key=True)
    sub_base = Column(Text, nullable=False)
    shopee_valor = Column(Numeric(12, 2), nullable=True)
    ml_valor = Column(Numeric(12, 2), nullable=True)
    avulso_valor = Column(Numeric(12, 2), nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    def __repr__(self) -> str:
        return f"<BasePrecoPagar id_base={self.id_base} sub_base={self.sub_base!r}>"


# ==========================
# Tabela: saidas
# ==========================
class Saida(Base):
    __tablename__ = "saidas"

    id_saida = Column(BigInteger, primary_key=True)
    timestamp = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    data = Column(Date, nullable=False, server_default=text("CURRENT_DATE"))

    sub_base = Column(Text, nullable=True)
    base = Column(Text, nullable=True)  # de onde veio a mercadoria
    username = Column(Text, nullable=True)
    entregador_id = Column(BigInteger, nullable=True)
    entregador = Column(Text, nullable=True)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="SET NULL"), nullable=True)
    # Destino de entrega da base parceira. Exclusivo com motoboy_id.
    repasse_base_id = Column(BigInteger, ForeignKey("base.id_base", ondelete="RESTRICT"), nullable=True)
    # Deprecated: preferir evento "entregue" em saida_historico para data/hora; mantido em transição.
    data_hora_entrega = Column(DateTime(timezone=False), nullable=True)

    codigo = Column(Text, nullable=True)
    servico = Column(Text, nullable=True, server_default=text("'padrao'::text"))
    status = Column(Text, nullable=True, server_default=text("'saiu'::text"))
    id_coleta = Column(BigInteger, ForeignKey("coletas.id_coleta"), nullable=True)
    qr_payload_raw = Column(Text, nullable=True)  # Payload bruto do QR (ML) para gerar etiqueta reconhecível
    ml_shipment_id = Column(BigInteger, nullable=True, index=True)  # vínculo envio ML (evita duplicata no auto-fill)
    hub_shipment_id = Column(BigInteger, nullable=True, index=True)  # envio canônico do Hub; unique por (sub_base, hub_shipment_id)
    ml_order_id = Column(BigInteger, nullable=True)  # opcional: id do pedido no ML
    ml_pack_id = Column(BigInteger, nullable=True)  # Pack ID exibido na etiqueta ML (quando a venda tem pack)
    shopee_order_sn = Column(Text, nullable=True)  # nº do pedido Shopee; o código do pacote é o rastreio BR…
    data_venda = Column(DateTime(timezone=False), nullable=True)  # venda no ML/Shopee (horário de Brasília)
    # ML/Shopee cancelou o pedido já coletado: status não muda, operador verifica a devolução.
    plataforma_cancelado_em = Column(DateTime(timezone=False), nullable=True)
    is_grande = Column(Boolean, nullable=False, server_default=text("false"))  # pacote G (Grande); espelha categoria_g_id
    categoria_g_id = Column(BigInteger, ForeignKey("pacote_g_categoria.id", ondelete="RESTRICT"), nullable=True)
    # Última marcação de tamanho (fora do saida_historico para não virar "última ação").
    categoria_g_atualizado_em = Column(DateTime(timezone=False), nullable=True)
    categoria_g_atualizado_por = Column(BigInteger, nullable=True)
    avulso_lote_id = Column(BigInteger, nullable=True, index=True)
    avulso_criado_excepcional = Column(Boolean, nullable=False, server_default=text("false"))

    coleta = relationship("Coleta", back_populates="saidas")

    def __repr__(self) -> str:
        return f"<Saida id_saida={self.id_saida} data={self.data} servico={self.servico!r}>"


# ==========================
# Tabela: entregador
# ==========================
class Entregador(Base):
    __tablename__ = "entregador"
    __table_args__ = (
        UniqueConstraint("sub_base", "username_entregador", name="uq_entregador_subbase_username"),
    )

    id_entregador = Column(BigInteger, primary_key=True)
    sub_base = Column(Text, nullable=True)  # base herdada do solicitante

    # dados do entregador
    nome = Column(Text, nullable=False)
    telefone = Column(Text, nullable=False)
    documento = Column(Text, nullable=True)

    ativo = Column(Boolean, nullable=False, server_default=text("false"))
    data_cadastro = Column(Date, nullable=False, server_default=text("CURRENT_DATE"))

    # endereço
    rua = Column(Text, nullable=False)
    numero = Column(Text, nullable=False)
    complemento = Column(Text, nullable=False)
    cep = Column(Text, nullable=False)
    cidade = Column(Text, nullable=False)
    bairro = Column(Text, nullable=False)

    # perfil coletador
    coletador = Column(Boolean, nullable=False, server_default=text("false"))
    username_entregador = Column(Text, nullable=True)

    preco = relationship("EntregadorPreco", uselist=False, back_populates="entregador")

    def __repr__(self) -> str:
        return f"<Entregador id_entregador={self.id_entregador} nome={self.nome!r} coletador={self.coletador}>"


# ==========================
# Tabela: entregador_preco_global
# ==========================
class EntregadorPrecoGlobal(Base):
    __tablename__ = "entregador_preco_global"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False, unique=True)

    shopee_valor = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    ml_valor = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    avulso_valor = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    coleta_valor = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    considerar_pacote_g_adicional = Column(Boolean, nullable=False, server_default=text("false"))

    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    def __repr__(self) -> str:
        return f"<EntregadorPrecoGlobal id={self.id} sub_base={self.sub_base!r}>"


# ==========================
# Tabela: pacote_g_categoria
# ==========================
class PacoteGCategoria(Base):
    __tablename__ = "pacote_g_categoria"
    __table_args__ = (
        UniqueConstraint("sub_base", "nome", name="uq_pacote_g_categoria_nome"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    nome = Column(Text, nullable=False)
    descricao = Column(Text, nullable=True)
    # multiplicador: adicional = preço do serviço × valor | valor_fixo: adicional = valor em R$
    motoboy_modo = Column(Text, nullable=False, server_default=text("'multiplicador'"))
    motoboy_valor = Column(Numeric(12, 2), nullable=False, server_default=text("1.00"))
    base_modo = Column(Text, nullable=False, server_default=text("'valor_fixo'"))
    base_valor = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    ordem = Column(Integer, nullable=False, server_default=text("0"))
    ativo = Column(Boolean, nullable=False, server_default=text("true"))

    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    def __repr__(self) -> str:
        return f"<PacoteGCategoria id={self.id} sub_base={self.sub_base!r} nome={self.nome!r}>"


# ==========================
# Tabela: entregador_preco
# ==========================
class EntregadorPreco(Base):
    __tablename__ = "entregador_preco"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    id_entregador = Column(
        BigInteger,
        ForeignKey("entregador.id_entregador"),
        nullable=False,
        unique=True,
    )

    shopee_valor = Column(Numeric(12, 2), nullable=True)
    ml_valor = Column(Numeric(12, 2), nullable=True)
    avulso_valor = Column(Numeric(12, 2), nullable=True)
    coleta_valor = Column(Numeric(12, 2), nullable=True)

    usa_preco_global = Column(Boolean, nullable=False, server_default=text("true"))

    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    entregador = relationship("Entregador", back_populates="preco")

    def __repr__(self) -> str:
        return f"<EntregadorPreco id={self.id} id_entregador={self.id_entregador}>"


# ==========================
# Tabela: mercado_livre_tokens
# ==========================
class MercadoLivreToken(Base):
    __tablename__ = "mercado_livre_tokens"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id_ml = Column(BigInteger, nullable=False)
    sub_base = Column(Text, nullable=True)
    access_token = Column(Text, nullable=False)
    refresh_token = Column(Text, nullable=False)
    expires_at = Column(DateTime(timezone=False), nullable=False)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    def __repr__(self) -> str:
        return f"<MercadoLivreToken id={self.id} user_id_ml={self.user_id_ml}>"


# ==========================
# Tabela: ml_conexoes (ML Int - integração transportadora/seller)
# ==========================
class MLConexao(Base):
    __tablename__ = "ml_conexoes"
    __table_args__ = (
        UniqueConstraint("user_id_ml", "sub_base", name="uq_ml_conexoes_user_sub_base"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False, index=True)
    user_id_ml = Column(BigInteger, nullable=False, index=True)
    user_nickname_ml = Column(Text, nullable=True)
    # Seller cadastrado (tabela base). Sem vínculo o sync cria o cadastro mínimo.
    id_base = Column(BigInteger, ForeignKey("base.id_base", ondelete="SET NULL"), nullable=True, index=True)
    access_token = Column(Text, nullable=False)
    refresh_token = Column(Text, nullable=False)
    expires_at = Column(DateTime(timezone=False), nullable=False)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    atualizado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    def __repr__(self) -> str:
        return f"<MLConexao id={self.id} user_id_ml={self.user_id_ml} sub_base={self.sub_base!r}>"


# ==========================
# Tabela: shopee_tokens
# ==========================
class ShopeeToken(Base):
    __tablename__ = "shopee_tokens"
    __table_args__ = (
        UniqueConstraint("shop_id", "sub_base", name="uq_shopee_tokens_shop_sub_base"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    shop_id = Column(BigInteger, nullable=False)
    main_account_id = Column(BigInteger, nullable=True)
    sub_base = Column(Text, nullable=True)
    shop_name = Column(Text, nullable=True)  # nome da loja (Get Shop Info API)
    # Seller cadastrado (tabela base). Sem vínculo o sync cria o cadastro mínimo.
    id_base = Column(BigInteger, ForeignKey("base.id_base", ondelete="SET NULL"), nullable=True, index=True)

    access_token = Column(Text, nullable=False)
    refresh_token = Column(Text, nullable=True)
    expires_at = Column(DateTime(timezone=False), nullable=True)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    def __repr__(self) -> str:
        return f"<ShopeeToken id={self.id} shop_id={self.shop_id}>"


# ==========================
# Tabela: owner_cobranca_itens
# ==========================
class OwnerCobrancaItem(Base):
    __tablename__ = "owner_cobranca_itens"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    id_coleta = Column(BigInteger, nullable=True)
    id_saida = Column(BigInteger, nullable=True)

    valor = Column(Numeric(12, 2), nullable=False)
    timestamp = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)

    periodo_inicio = Column(Date, nullable=True)
    periodo_fim = Column(Date, nullable=True)
    fechado = Column(Boolean, nullable=False, server_default=text("false"))
    cancelado = Column(Boolean, nullable=False, server_default=text("false"))


# ==========================
# Cobrança de Owners (Financeiro, somente root)
# ==========================
class OwnerConfiguracaoCobranca(Base):
    __tablename__ = "owner_configuracao_cobranca"
    __table_args__ = (UniqueConstraint("owner_id", name="uq_owner_config_cobranca_owner"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, ForeignKey("owner.id_owner", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=False)
    modelo = Column(Text, nullable=False)  # coleta_saida | entrada_saida | coleta_entrada_saida | somente_saida
    modelo_sugerido = Column(Text, nullable=True)
    periodicidade = Column(Text, nullable=False, server_default=text("'quinzenal'"))  # quinzenal | mensal
    status = Column(Text, nullable=False, server_default=text("'pendente_confirmacao'"))  # pendente_confirmacao | confirmado
    razao_social = Column(Text, nullable=True)
    documento = Column(Text, nullable=True)
    telefone = Column(Text, nullable=True)
    endereco = Column(Text, nullable=True)
    contato_financeiro = Column(Text, nullable=True)
    observacao = Column(Text, nullable=True)
    # Faturar depois de N dias do fim do período. Nulo = prazo não definido.
    dias_faturamento = Column(Integer, nullable=True)
    confirmado_por = Column(BigInteger, nullable=True)
    confirmado_em = Column(DateTime(timezone=False), nullable=True)
    atualizado_por = Column(BigInteger, nullable=True)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    atualizado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class OwnerPrecoVigencia(Base):
    __tablename__ = "owner_preco_vigencia"
    __table_args__ = (
        UniqueConstraint("owner_id", "escopo", "inicio", name="uq_owner_preco_vigencia_escopo_inicio"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, ForeignKey("owner.id_owner", ondelete="CASCADE"), nullable=False)
    # bases = preço histórico; sellers = segundo preço da cobrança dual.
    escopo = Column(Text, nullable=False, server_default=text("'bases'"))
    valor = Column(Numeric(12, 4), nullable=False)
    inicio = Column(Date, nullable=False)
    fim = Column(Date, nullable=True)
    motivo = Column(Text, nullable=True)
    criado_por = Column(BigInteger, nullable=True)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class OwnerApuracao(Base):
    """Aceite Conferido de período aberto. Não guarda quantidade; cai se o hash mudar."""

    __tablename__ = "owner_apuracao"
    __table_args__ = (
        UniqueConstraint("owner_id", "periodo_inicio", "periodo_fim", name="uq_owner_apuracao_periodo"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, ForeignKey("owner.id_owner", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=False)
    periodo_inicio = Column(Date, nullable=False)
    periodo_fim = Column(Date, nullable=False)
    hash = Column(Text, nullable=False)
    conferido_por = Column(BigInteger, nullable=True)
    conferido_por_username = Column(Text, nullable=True)
    conferido_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class OwnerApuracaoDecisao(Base):
    __tablename__ = "owner_apuracao_decisao"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, ForeignKey("owner.id_owner", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=False)
    periodo_inicio = Column(Date, nullable=False)
    periodo_fim = Column(Date, nullable=False)
    tipo = Column(Text, nullable=False)  # volumes_distintos | vinculo_codigos | ajuste_quantidade
    id_coleta = Column(BigInteger, nullable=False)
    servico = Column(Text, nullable=False)  # shopee | mercado_livre | avulso
    codigos = Column(JSON, nullable=True)
    quantidade_ajustada = Column(Integer, nullable=True)
    motivo = Column(Text, nullable=False)
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    criado_por = Column(BigInteger, nullable=True)
    criado_por_username = Column(Text, nullable=True)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    revogado_por = Column(BigInteger, nullable=True)
    revogado_em = Column(DateTime(timezone=False), nullable=True)


class OwnerFechamento(Base):
    __tablename__ = "owner_fechamento"
    __table_args__ = (
        UniqueConstraint(
            "owner_id", "periodo_inicio", "periodo_fim", "versao", name="uq_owner_fechamento_versao"
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, ForeignKey("owner.id_owner", ondelete="RESTRICT"), nullable=False)
    sub_base = Column(Text, nullable=False)
    periodo_inicio = Column(Date, nullable=False)
    periodo_fim = Column(Date, nullable=False)
    versao = Column(Integer, nullable=False, server_default=text("1"))
    status = Column(Text, nullable=False, server_default=text("'fechado'"))  # fechado | informado | reaberto | anulado
    modelo = Column(Text, nullable=False)
    periodicidade = Column(Text, nullable=False)
    preco_unitario = Column(Numeric(12, 4), nullable=False)
    qtd_bruto = Column(Integer, nullable=False, server_default=text("0"))
    qtd_cancelados = Column(Integer, nullable=False, server_default=text("0"))
    qtd_faturavel = Column(Integer, nullable=False, server_default=text("0"))
    qtd_desconsiderados = Column(Integer, nullable=False, server_default=text("0"))
    valor_pacotes = Column(Numeric(14, 2), nullable=False, server_default=text("0"))
    valor_ajustes = Column(Numeric(14, 2), nullable=False, server_default=text("0"))
    valor_total = Column(Numeric(14, 2), nullable=False, server_default=text("0"))
    hash = Column(Text, nullable=False)
    data_faturamento = Column(Date, nullable=True)
    qtd_sellers = Column(Integer, nullable=True)
    preco_sellers = Column(Numeric(12, 4), nullable=True)
    valor_sellers = Column(Numeric(14, 2), nullable=True)
    qtd_bases = Column(Integer, nullable=True)
    preco_bases = Column(Numeric(12, 4), nullable=True)
    valor_bases = Column(Numeric(14, 2), nullable=True)
    owner_snapshot = Column(JSON, nullable=False, server_default=text("'{}'::jsonb"))
    config_snapshot = Column(JSON, nullable=False, server_default=text("'{}'::jsonb"))
    observacao = Column(Text, nullable=True)
    fechado_por = Column(BigInteger, nullable=True)
    fechado_por_username = Column(Text, nullable=True)
    fechado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    informado_por = Column(BigInteger, nullable=True)
    informado_em = Column(DateTime(timezone=False), nullable=True)
    reaberto_por = Column(BigInteger, nullable=True)
    reaberto_em = Column(DateTime(timezone=False), nullable=True)
    reaberto_motivo = Column(Text, nullable=True)
    anulado_por = Column(BigInteger, nullable=True)
    anulado_em = Column(DateTime(timezone=False), nullable=True)
    anulado_motivo = Column(Text, nullable=True)


class OwnerFechamentoComposicao(Base):
    __tablename__ = "owner_fechamento_composicao"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    fechamento_id = Column(BigInteger, ForeignKey("owner_fechamento.id", ondelete="CASCADE"), nullable=False)
    classificacao = Column(Text, nullable=False)
    quantidade = Column(Integer, nullable=False, server_default=text("0"))
    valor = Column(Numeric(14, 2), nullable=False, server_default=text("0"))
    ordem = Column(Integer, nullable=False, server_default=text("0"))


class OwnerFechamentoItem(Base):
    __tablename__ = "owner_fechamento_item"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    fechamento_id = Column(BigInteger, ForeignKey("owner_fechamento.id", ondelete="CASCADE"), nullable=False)
    tipo = Column(Text, nullable=False)  # codigo | manual
    codigo = Column(Text, nullable=True)
    id_saida = Column(BigInteger, nullable=True)
    id_coleta = Column(BigInteger, nullable=True)
    avulso_lote_id = Column(BigInteger, nullable=True)
    servico = Column(Text, nullable=True)
    base = Column(Text, nullable=True)
    data_competencia = Column(Date, nullable=True)
    origem = Column(Text, nullable=False)
    status_financeiro = Column(Text, nullable=False)  # cobrado | nao_cobrado | reconciliado
    motivo = Column(Text, nullable=True)
    quantidade = Column(Integer, nullable=False, server_default=text("1"))
    is_grande = Column(Boolean, nullable=False, server_default=text("false"))
    status_operacional = Column(Text, nullable=True)
    escopo_preco = Column(Text, nullable=True)  # sellers | bases; nulo no fechamento antigo
    preco_unitario = Column(Numeric(12, 4), nullable=True)


class OwnerFechamentoAjuste(Base):
    __tablename__ = "owner_fechamento_ajuste"
    __table_args__ = (UniqueConstraint("chave_idempotencia", name="uq_owner_fechamento_ajuste_chave"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, ForeignKey("owner.id_owner", ondelete="RESTRICT"), nullable=False)
    sub_base = Column(Text, nullable=False)
    fechamento_origem_id = Column(BigInteger, ForeignKey("owner_fechamento.id", ondelete="SET NULL"), nullable=True)
    fechamento_aplicado_id = Column(BigInteger, ForeignKey("owner_fechamento.id", ondelete="SET NULL"), nullable=True)
    tipo = Column(Text, nullable=False)  # acrescimo | desconto | credito | correcao | isencao
    valor = Column(Numeric(14, 2), nullable=False)
    motivo = Column(Text, nullable=False)
    chave_idempotencia = Column(Text, nullable=False)
    # Ajuste do próprio período (antes do fechamento); NULL = veio de um fechamento anterior.
    periodo_inicio = Column(Date, nullable=True)
    periodo_fim = Column(Date, nullable=True)
    percentual = Column(Numeric(5, 2), nullable=True)
    removido_em = Column(DateTime(timezone=False), nullable=True)
    removido_por_username = Column(Text, nullable=True)
    criado_por = Column(BigInteger, nullable=True)
    criado_por_username = Column(Text, nullable=True)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class OwnerFechamentoHistorico(Base):
    __tablename__ = "owner_fechamento_historico"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, nullable=False)
    periodo_inicio = Column(Date, nullable=False)
    periodo_fim = Column(Date, nullable=False)
    fechamento_id = Column(BigInteger, ForeignKey("owner_fechamento.id", ondelete="SET NULL"), nullable=True)
    acao = Column(Text, nullable=False)
    status_anterior = Column(Text, nullable=True)
    status_novo = Column(Text, nullable=True)
    motivo = Column(Text, nullable=True)
    detalhes = Column(JSON, nullable=True)
    user_id = Column(BigInteger, nullable=True)
    username = Column(Text, nullable=True)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class OwnerUnidadeFaturada(Base):
    __tablename__ = "owner_unidade_faturada"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    fechamento_id = Column(BigInteger, ForeignKey("owner_fechamento.id", ondelete="CASCADE"), nullable=False)
    owner_id = Column(BigInteger, nullable=False)
    sub_base = Column(Text, nullable=False)
    codigo = Column(Text, nullable=False)
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


# ==========================
# Tabela: entregador_fechamentos
# ==========================
class EntregadorFechamento(Base):
    __tablename__ = "entregador_fechamentos"
    __table_args__ = (
        # Unicidade por executor: entregador (id_entregador) ou motoboy (id_motoboy)
        UniqueConstraint(
            "sub_base", "id_entregador", "id_motoboy", "periodo_inicio", "periodo_fim",
            name="uq_entregador_fechamento_periodo",
        ),
        # A constraint acima não protege por causa do NULL; ver migrations/entregador_fechamento_unicidade.sql.
        Index(
            "uq_entregador_fechamento_motoboy_periodo",
            "sub_base", "id_motoboy", "periodo_inicio", "periodo_fim",
            unique=True,
            postgresql_where=text("id_motoboy IS NOT NULL"),
            sqlite_where=text("id_motoboy IS NOT NULL"),
        ),
        Index(
            "uq_entregador_fechamento_entregador_periodo",
            "sub_base", "id_entregador", "periodo_inicio", "periodo_fim",
            unique=True,
            postgresql_where=text("id_entregador IS NOT NULL"),
            sqlite_where=text("id_entregador IS NOT NULL"),
        ),
    )

    id_fechamento = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    id_entregador = Column(BigInteger, nullable=True)  # FK lógico para entregador.id_entregador
    id_motoboy = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=True)
    username_entregador = Column(Text, nullable=True)  # nome/username do entregador ou do user do motoboy

    periodo_inicio = Column(Date, nullable=False)
    periodo_fim = Column(Date, nullable=False)

    valor_base = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    valor_entregas = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    valor_coletas = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    qtd_dias_coleta = Column(Integer, nullable=False, server_default=text("0"))
    valor_adicao = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    motivo_adicao = Column(Text, nullable=True)
    valor_subtracao = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    motivo_subtracao = Column(Text, nullable=True)

    # Contagem nos apps: só a diferença para o sistema entra no valor final; o valor base não muda.
    qtd_app_flex = Column(Integer, nullable=True)
    qtd_app_shopee = Column(Integer, nullable=True)
    qtd_sistema_flex = Column(Integer, nullable=True)
    qtd_sistema_shopee = Column(Integer, nullable=True)
    preco_acerto_flex = Column(Numeric(12, 2), nullable=True)
    preco_acerto_shopee = Column(Numeric(12, 2), nullable=True)
    valor_acerto_apps = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))

    valor_final = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    status = Column(Text, nullable=False, server_default=text("'fechado'::text"))

    criado_em = Column(DateTime(timezone=False), server_default=func.now())
    pdf_object_key = Column(Text, nullable=True)
    pdf_gerado_em = Column(DateTime(timezone=False), nullable=True)
    pago_em = Column(DateTime(timezone=False), nullable=True)
    pago_por = Column(Text, nullable=True)

    def __repr__(self) -> str:
        return (
            f"<EntregadorFechamento id_fechamento={self.id_fechamento} "
            f"id_entregador={self.id_entregador} id_motoboy={self.id_motoboy} status={self.status!r}>"
        )


class EntregadorFechamentoColetaItem(Base):
    __tablename__ = "entregador_fechamento_coleta_itens"
    __table_args__ = (
        UniqueConstraint("id_fechamento", "data", name="uq_entregador_fechamento_coleta_dia"),
        UniqueConstraint("sub_base", "motoboy_id", "data", name="uq_entregador_coleta_motoboy_dia"),
    )

    id_item = Column(BigInteger, primary_key=True, autoincrement=True)
    id_fechamento = Column(
        BigInteger,
        ForeignKey("entregador_fechamentos.id_fechamento", ondelete="CASCADE"),
        nullable=False,
    )
    sub_base = Column(Text, nullable=False)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="RESTRICT"), nullable=False)
    data = Column(Date, nullable=False)
    bases = Column(JSON, nullable=False, server_default=text("'[]'::json"))
    valor_diaria = Column(Numeric(12, 2), nullable=False)
    criado_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


# ==========================
# Tabela: base_fechamentos
# ==========================
class BaseFechamento(Base):
    __tablename__ = "base_fechamentos"
    __table_args__ = (
        UniqueConstraint(
            "sub_base", "base", "periodo_inicio", "periodo_fim",
            name="uq_base_fechamento_periodo",
        ),
    )

    id_fechamento = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    base = Column(Text, nullable=False)

    periodo_inicio = Column(Date, nullable=False)
    periodo_fim = Column(Date, nullable=False)

    valor_bruto = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    valor_cancelados = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    valor_g = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    valor_adicao = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    motivo_adicao = Column(Text, nullable=True)
    valor_subtracao = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    motivo_subtracao = Column(Text, nullable=True)
    valor_final = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    status = Column(Text, nullable=False, server_default=text("'GERADO'"))

    criado_em = Column(DateTime(timezone=False), server_default=func.now())
    recebido_em = Column(DateTime(timezone=False), nullable=True)
    recebido_por = Column(Text, nullable=True)

    itens = relationship("BaseFechamentoItem", back_populates="fechamento", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return (
            f"<BaseFechamento id_fechamento={self.id_fechamento} "
            f"base={self.base!r} status={self.status!r}>"
        )


# ==========================
# Tabela: base_fechamento_itens
# ==========================
class BaseFechamentoItem(Base):
    __tablename__ = "base_fechamento_itens"
    __table_args__ = (
        UniqueConstraint("id_fechamento", "data", name="uq_base_fechamento_item_data"),
    )

    id_item = Column(BigInteger, primary_key=True, autoincrement=True)
    id_fechamento = Column(BigInteger, ForeignKey("base_fechamentos.id_fechamento", ondelete="CASCADE"), nullable=False)

    data = Column(Date, nullable=False)

    shopee = Column(Integer, nullable=False, server_default=text("0"))
    mercado_livre = Column(Integer, nullable=False, server_default=text("0"))
    avulso = Column(Integer, nullable=False, server_default=text("0"))

    cancelados_shopee = Column(Integer, nullable=False, server_default=text("0"))
    cancelados_ml = Column(Integer, nullable=False, server_default=text("0"))
    cancelados_avulso = Column(Integer, nullable=False, server_default=text("0"))
    pacotes_g = Column(Integer, nullable=False, server_default=text("0"))  # quantidade G no dia (agregado de Saida.is_grande)
    g_shopee = Column(Integer, nullable=False, server_default=text("0"))
    g_ml = Column(Integer, nullable=False, server_default=text("0"))
    g_avulso = Column(Integer, nullable=False, server_default=text("0"))
    g_categorias = Column(JSON, nullable=True)

    fechamento = relationship("BaseFechamento", back_populates="itens")

    def __repr__(self) -> str:
        return f"<BaseFechamentoItem id_item={self.id_item} data={self.data}>"


# ==========================
# Tabela: saidas_detail
# ==========================
class SaidaDetail(Base):
    __tablename__ = "saidas_detail"

    id_detail = Column(BigInteger, primary_key=True, autoincrement=True)

    id_saida = Column(BigInteger, nullable=False)
    id_entregador = Column(BigInteger, nullable=True)  # null quando status = Aguardando coleta (ML auto-fill)

    status = Column(Text, nullable=False, server_default=text("'Em Rota'"))
    tentativa = Column(Integer, nullable=False, server_default=text("1"))

    motivo_ocorrencia = Column(Text, nullable=True)
    observacao_ocorrencia = Column(Text, nullable=True)

    tipo_recebedor = Column(Text, nullable=True)
    nome_recebedor = Column(Text, nullable=True)
    tipo_documento = Column(Text, nullable=True)
    numero_documento = Column(Text, nullable=True)
    observacao_entrega = Column(Text, nullable=True)

    foto_url = Column(Text, nullable=True)

    dest_nome = Column(Text, nullable=True)
    dest_rua = Column(Text, nullable=True)
    dest_numero = Column(Text, nullable=True)
    dest_complemento = Column(Text, nullable=True)
    dest_bairro = Column(Text, nullable=True)
    dest_cidade = Column(Text, nullable=True)
    dest_estado = Column(Text, nullable=True)
    dest_cep = Column(Text, nullable=True)
    dest_contato = Column(Text, nullable=True)

    latitude = Column(Numeric(12, 8), nullable=True)
    longitude = Column(Numeric(12, 8), nullable=True)
    endereco_formatado = Column(Text, nullable=True)
    endereco_origem = Column(Text, nullable=True)  # manual | ocr | voz | suggestion | mapa | google_places
    coord_precision = Column(Text, nullable=True)  # rooftop | street | approx
    geocode_source = Column(Text, nullable=True)
    geocode_score = Column(Numeric(5, 2), nullable=True)
    geocoded_at = Column(DateTime(timezone=False), nullable=True)

    timestamp = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)

    def __repr__(self):
        return f"<SaidaDetail id_detail={self.id_detail} id_saida={self.id_saida}>"


# ==========================
# Tabela: motivo_ausencia
# ==========================
class MotivoAusencia(Base):
    __tablename__ = "motivo_ausencia"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    descricao = Column(Text, nullable=False)
    ativo = Column(Boolean, nullable=False, server_default=text("true"))

    def __repr__(self) -> str:
        return f"<MotivoAusencia id={self.id} descricao={self.descricao!r}>"


# ==========================
# Tabela: pedido_campos_obrigatorios_config
# ==========================
class PedidoCamposObrigatoriosConfig(Base):
    __tablename__ = "pedido_campos_obrigatorios_config"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    servico = Column(Text, nullable=False)
    contexto = Column(Text, nullable=False, server_default=text("'AMBOS'"))
    campos_obrigatorios = Column(Text, nullable=False, server_default=text("'[]'"))
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now(), onupdate=func.now())

    def __repr__(self) -> str:
        return (
            f"<PedidoCamposObrigatoriosConfig id={self.id} sub_base={self.sub_base!r} "
            f"servico={self.servico!r} contexto={self.contexto!r} ativo={self.ativo}>"
        )


# ==========================
# Tabela: avulso_lote
# ==========================
class AvulsoLote(Base):
    __tablename__ = "avulso_lote"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    origem = Column(Text, nullable=False)  # coleta | entrada | saida_excecao | saida
    quantidade = Column(Integer, nullable=False, server_default=text("1"))
    criado_por = Column(BigInteger, nullable=True)
    motivo_excepcional = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    def __repr__(self) -> str:
        return f"<AvulsoLote id={self.id} sub_base={self.sub_base!r} origem={self.origem!r}>"


# ==========================
# Tabela: avulso_campo_config
# ==========================
class AvulsoCampoConfig(Base):
    __tablename__ = "avulso_campo_config"
    __table_args__ = (
        UniqueConstraint("sub_base", "contexto", "chave", name="uq_avulso_campo_config_sub_ctx_chave"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    contexto = Column(Text, nullable=False, server_default=text("'TODOS_AVULSO'"))
    chave = Column(Text, nullable=False)
    label = Column(Text, nullable=False)
    tipo = Column(Text, nullable=False, server_default=text("'texto'"))
    obrigatorio = Column(Boolean, nullable=False, server_default=text("false"))
    usar_na_identificacao = Column(Boolean, nullable=False, server_default=text("false"))
    exibir_na_selecao = Column(Boolean, nullable=False, server_default=text("true"))
    ordem = Column(Integer, nullable=False, server_default=text("0"))
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    opcoes_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now(), onupdate=func.now())

    def __repr__(self) -> str:
        return (
            f"<AvulsoCampoConfig id={self.id} sub_base={self.sub_base!r} "
            f"chave={self.chave!r} contexto={self.contexto!r}>"
        )


# ==========================
# Tabela: avulso_campo_valor
# ==========================
class AvulsoCampoValor(Base):
    __tablename__ = "avulso_campo_valor"
    __table_args__ = (
        UniqueConstraint("id_saida", "campo_config_id", name="uq_avulso_campo_valor_saida_campo"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    id_saida = Column(BigInteger, nullable=False, index=True)
    campo_config_id = Column(BigInteger, ForeignKey("avulso_campo_config.id", ondelete="CASCADE"), nullable=False)
    valor_texto = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now(), onupdate=func.now())

    def __repr__(self) -> str:
        return f"<AvulsoCampoValor id={self.id} id_saida={self.id_saida} campo={self.campo_config_id}>"


# ==========================
# Tabela: saida_historico
# ==========================
class SaidaHistorico(Base):
    __tablename__ = "saida_historico"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    id_saida = Column(BigInteger, nullable=False, index=True)
    evento = Column(Text, nullable=False)
    status_anterior = Column(Text, nullable=True)
    status_novo = Column(Text, nullable=True)
    motoboy_id_anterior = Column(BigInteger, nullable=True)
    motoboy_id_novo = Column(BigInteger, nullable=True)
    user_id = Column(BigInteger, nullable=True)
    timestamp = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    payload = Column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"<SaidaHistorico id={self.id} id_saida={self.id_saida} evento={self.evento!r}>"


# ==========================
# Tabelas: saida_sessoes / saida_sessao_itens
# ==========================
class SaidaSessao(Base):
    __tablename__ = "saida_sessoes"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, ForeignKey("owner.id_owner", ondelete="SET NULL"), nullable=True)
    sub_base = Column(Text, nullable=False)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False)
    data_ref = Column(Date, nullable=False)
    estado = Column(Text, nullable=False, server_default=text("'ABERTA'"))
    versao = Column(Integer, nullable=False, server_default=text("1"))
    aberta_por_user_id = Column(BigInteger, nullable=True)
    finalizada_por_user_id = Column(BigInteger, nullable=True)
    cancelada_por_user_id = Column(BigInteger, nullable=True)
    confirmada_por_user_id = Column(BigInteger, nullable=True)
    criada_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    atualizada_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now(), onupdate=func.now())
    finalizada_em = Column(DateTime(timezone=False), nullable=True)
    cancelada_em = Column(DateTime(timezone=False), nullable=True)
    confirmada_em = Column(DateTime(timezone=False), nullable=True)
    motivo_cancelamento = Column(Text, nullable=True)
    total_snapshot = Column(Integer, nullable=False, server_default=text("0"))
    total_shopee_snapshot = Column(Integer, nullable=False, server_default=text("0"))
    total_ml_snapshot = Column(Integer, nullable=False, server_default=text("0"))
    total_avulso_snapshot = Column(Integer, nullable=False, server_default=text("0"))

    itens = relationship("SaidaSessaoItem", back_populates="sessao", cascade="all, delete-orphan")


class SaidaSessaoItem(Base):
    __tablename__ = "saida_sessao_itens"
    __table_args__ = (
        UniqueConstraint("sessao_id", "id_saida", name="uq_saida_sessao_item_sessao_saida"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sessao_id = Column(BigInteger, ForeignKey("saida_sessoes.id", ondelete="CASCADE"), nullable=False)
    # Sem FK destrutiva: o snapshot deve sobreviver à exclusão operacional da saída.
    id_saida = Column(BigInteger, nullable=False)
    codigo_snapshot = Column(Text, nullable=True)
    servico_snapshot = Column(Text, nullable=True)
    status_snapshot = Column(Text, nullable=True)
    incluido_por_user_id = Column(BigInteger, nullable=True)
    incluido_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    ativo_operacional = Column(Boolean, nullable=False, server_default=text("true"))
    removido_em = Column(DateTime(timezone=False), nullable=True)
    removido_por_user_id = Column(BigInteger, nullable=True)
    motivo_remocao = Column(Text, nullable=True)

    sessao = relationship("SaidaSessao", back_populates="itens")


class SaidaConfirmacaoIdempotencia(Base):
    """Resultado persistido da confirmação do motoboy. A chave é da tentativa, não do histórico."""

    __tablename__ = "saida_confirmacao_idempotencia"
    __table_args__ = (
        UniqueConstraint(
            "sub_base",
            "motoboy_id",
            "chave",
            name="uq_saida_confirmacao_idem_sub_motoboy_chave",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    owner_id = Column(BigInteger, nullable=True)
    sub_base = Column(Text, nullable=False)
    motoboy_id = Column(BigInteger, nullable=False)
    chave = Column(Text, nullable=False)
    resultado_json = Column(Text, nullable=False)
    criada_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


# ==========================
# Tabela: conferencia_saida
# ==========================
class ConferenciaSaida(Base):
    __tablename__ = "conferencia_saida"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sessao_id = Column(BigInteger, ForeignKey("saida_sessoes.id", ondelete="CASCADE"), nullable=True)
    sub_base = Column(Text, nullable=False)
    owner_id = Column(BigInteger, ForeignKey("owner.id_owner", ondelete="SET NULL"), nullable=True)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False)
    data_ref = Column(Date, nullable=False)
    status = Column(Text, nullable=False, server_default=text("'pendente'"))
    conferido_por = Column(BigInteger, nullable=True)
    conferido_em = Column(DateTime(timezone=False), nullable=True)
    ultima_abertura_em = Column(DateTime(timezone=False), nullable=True)
    qtd_no_momento = Column(Integer, nullable=True)

    def __repr__(self) -> str:
        return (
            f"<ConferenciaSaida id={self.id} motoboy_id={self.motoboy_id} "
            f"data_ref={self.data_ref} status={self.status!r}>"
        )


# ==========================
# Tabela: maintenance_job_state
# ==========================
class MaintenanceJobState(Base):
    __tablename__ = "maintenance_job_state"

    job_name = Column(Text, primary_key=True)
    retention_days = Column(Integer, nullable=False, server_default=text("60"))
    last_saida_id = Column(BigInteger, nullable=False, server_default=text("0"))

    status = Column(Text, nullable=False, server_default=text("'idle'"))
    last_rows_historico = Column(Integer, nullable=False, server_default=text("0"))
    last_rows_saidas = Column(Integer, nullable=False, server_default=text("0"))
    last_duration_ms = Column(Integer, nullable=False, server_default=text("0"))

    last_run_started_at = Column(DateTime(timezone=False), nullable=True)
    last_run_finished_at = Column(DateTime(timezone=False), nullable=True)
    last_error = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now(), onupdate=func.now())

    def __repr__(self) -> str:
        return (
            f"<MaintenanceJobState job_name={self.job_name!r} status={self.status!r} "
            f"last_saida_id={self.last_saida_id}>"
        )


# ==========================
# Tabela: history_retention_policy (futuro por sub_base)
# ==========================
class HistoryRetentionPolicy(Base):
    __tablename__ = "history_retention_policy"
    __table_args__ = (
        UniqueConstraint("sub_base", name="uq_history_retention_policy_sub_base"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False, server_default=text("'__global__'"))  # __global__ = política default
    retention_days = Column(Integer, nullable=False, server_default=text("60"))
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now(), onupdate=func.now())

    def __repr__(self) -> str:
        return (
            f"<HistoryRetentionPolicy id={self.id} sub_base={self.sub_base!r} "
            f"retention_days={self.retention_days} ativo={self.ativo}>"
        )


# ==========================
# Tabela: rotas_motoboy
# ==========================
class RotasMotoboy(Base):
    __tablename__ = "rotas_motoboy"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=True)
    data = Column(Date, nullable=False)
    status = Column(Text, nullable=False, server_default=text("'ativa'"))  # preparando | ativa | finalizada | cancelada
    ordem_json = Column(Text, nullable=False)  # JSON array de id_saida
    parada_atual = Column(Integer, nullable=False, server_default=text("0"))
    iniciado_em = Column(DateTime(timezone=False), nullable=True)
    finalizado_em = Column(DateTime(timezone=False), nullable=True)
    updated_at = Column(DateTime(timezone=False), nullable=True)
    # Routing metadata (Google Route Optimization / OSRM)
    optimization_mode = Column(Text, nullable=True)  # google | osrm | priority_soft | nearest_fallback
    geometry_provider = Column(Text, nullable=True)  # google | osrm
    geometry_status = Column(Text, nullable=True)  # valid | stale | missing | failed
    route_revision = Column(Integer, nullable=False, server_default=text("0"))
    geometry_order_hash = Column(Text, nullable=True)
    polyline_encoded = Column(Text, nullable=True)
    distancia_total_m = Column(Integer, nullable=True)
    duracao_total_s = Column(Integer, nullable=True)
    optimization_input_hash = Column(Text, nullable=True)
    optimized_at = Column(DateTime(timezone=True), nullable=True)
    motivo_encerramento = Column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"<RotasMotoboy id={self.id} motoboy_id={self.motoboy_id} status={self.status!r}>"


# ==========================
# Tabela: saida_transferencias_pendentes (PRD-013)
# ==========================
class SaidaTransferenciaPendente(Base):
    __tablename__ = "saida_transferencias_pendentes"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    id_saida = Column(BigInteger, nullable=False, index=True)
    sub_base = Column(Text, nullable=False)
    motoboy_origem_id = Column(
        BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False
    )
    motoboy_destino_id = Column(
        BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="SET NULL"), nullable=True
    )
    repasse_base_id = Column(BigInteger, nullable=True)
    solicitante_user_id = Column(BigInteger, nullable=True)
    solicitante_motoboy_id = Column(
        BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="SET NULL"), nullable=True
    )
    rota_id = Column(BigInteger, nullable=True)
    route_revision_ref = Column(Integer, nullable=True)
    status = Column(Text, nullable=False, server_default=text("'pendente'"))
    criada_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    resolvida_em = Column(DateTime(timezone=False), nullable=True)
    resolvida_por_user_id = Column(BigInteger, nullable=True)

    def __repr__(self) -> str:
        return (
            f"<SaidaTransferenciaPendente id={self.id} id_saida={self.id_saida} "
            f"status={self.status!r}>"
        )


# ==========================
# Tabela: route_optimization_requests (idempotência de otimização)
# ==========================
class RouteOptimizationRequest(Base):
    __tablename__ = "route_optimization_requests"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False)
    route_id = Column(BigInteger, ForeignKey("rotas_motoboy.id", ondelete="SET NULL"), nullable=True)
    idempotency_key = Column(Text, nullable=False)
    request_hash = Column(Text, nullable=True)
    route_revision = Column(Integer, nullable=True)
    status = Column(Text, nullable=False)  # pending | completed | failed
    response_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("sub_base", "motoboy_id", "idempotency_key", name="uq_route_opt_req_subbase_motoboy_key"),
    )

    def __repr__(self) -> str:
        return (
            f"<RouteOptimizationRequest id={self.id} key={self.idempotency_key!r} "
            f"status={self.status!r}>"
        )


# ==========================
# Tabela: motoboy_refresh_tokens
# ==========================
class MotoboyRefreshToken(Base):
    __tablename__ = "motoboy_refresh_tokens"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True)
    expires_at = Column(DateTime(timezone=False), nullable=False)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    last_activity_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    revoked_at = Column(DateTime(timezone=False), nullable=True)

    def __repr__(self) -> str:
        return f"<MotoboyRefreshToken id={self.id} user_id={self.user_id} motoboy_id={self.motoboy_id}>"


@event.listens_for(Saida, "after_update")
def saida_after_update(mapper, connection, target: Saida):
    """
    Recalcula automaticamente a coleta sempre que uma saída for alterada.
    """
    if not target.id_coleta:
        return

    # Lotes / updates em massa podem adiar o recálculo (1x por coleta no fim).
    try:
        from coleta_recalc_control import should_skip_recalcular_coleta

        if should_skip_recalcular_coleta():
            return
    except Exception:
        pass

    # Cria sessão vinculada a essa conexão
    db = Session(bind=connection)

    try:
        # Import atrasado para evitar circular import
        from coletas import recalcular_coleta

        recalcular_coleta(db, target.id_coleta)
        db.commit()
    except Exception:
        db.rollback()
        raise

# ==========================
# Tabela: logs_leitura
# ==========================
class LogLeitura(Base):
    __tablename__ = "logs_leitura"

    id = Column(BigInteger, primary_key=True, autoincrement=True)

    # escopo / auditoria
    sub_base = Column(Text, nullable=False, index=True)
    username = Column(Text, nullable=False, index=True)

    # contexto da leitura
    origem = Column(Text, nullable=False)   # camera | teclado
    tipo = Column(Text, nullable=False)     # saida | coleta

    codigo = Column(Text, nullable=True, index=True)

    # resultado final
    resultado = Column(Text, nullable=False)

    # contexto crítico para auditoria operacional
    role = Column(Integer, nullable=True)
    motoboy_id = Column(BigInteger, nullable=True)
    id_saida = Column(BigInteger, nullable=True, index=True)
    origem_app = Column(Text, nullable=True)
    endpoint = Column(Text, nullable=True)

    # métricas antigas (mantidas)
    delta_from_last_read_ms = Column(Numeric(12, 3), nullable=True)
    delta_read_to_send_ms = Column(Numeric(12, 3), nullable=True)
    delta_send_to_response_ms = Column(Numeric(12, 3), nullable=True)

    # timestamps
    ts_read = Column(Numeric(16, 6), nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())

    # métrica backend (header X-Backend-Process-Time)
    backend_processing_ms = Column(Numeric(12, 3), nullable=True)

    # contexto do device
    network_status = Column(Text, nullable=True)
    device_type = Column(Text, nullable=True)
    os = Column(Text, nullable=True)

    def __repr__(self) -> str:
        return (
            f"<LogLeitura id={self.id} tipo={self.tipo} "
            f"origem={self.origem} resultado={self.resultado}>"
        )


# ==========================
# Tabela: geocode_cache
# ==========================
class GeocodeCache(Base):
    __tablename__ = "geocode_cache"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key_hash = Column(Text, nullable=False, unique=True)
    query_normalizada = Column(Text, nullable=False)
    latitude = Column(Numeric(12, 8), nullable=False)
    longitude = Column(Numeric(12, 8), nullable=False)
    provider = Column(Text, nullable=True)
    confidence = Column(Numeric(6, 4), nullable=True)
    hit_count = Column(Integer, nullable=False, server_default=text("0"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    def __repr__(self) -> str:
        return f"<GeocodeCache id={self.id} key_hash={self.key_hash[:8]}…>"


# ==========================
# Tabela: enderecos_conhecidos
# ==========================
class EnderecoConhecido(Base):
    __tablename__ = "enderecos_conhecidos"

    id = Column(Integer, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    motoboy_id = Column(Integer, nullable=True)
    rua = Column(Text, nullable=False)
    numero = Column(Text, nullable=True)
    bairro = Column(Text, nullable=True)
    cidade = Column(Text, nullable=False)
    estado = Column(Text, nullable=False)
    cep = Column(Text, nullable=True)
    latitude = Column(Numeric(12, 8), nullable=False)
    longitude = Column(Numeric(12, 8), nullable=False)
    qtd_utilizacoes = Column(Integer, nullable=False, server_default=text("1"))
    ultima_utilizacao = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ==========================
# Tabela: suggestion_cache
# ==========================
class SuggestionCache(Base):
    __tablename__ = "suggestion_cache"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key_hash = Column(Text, nullable=False, unique=True)
    sub_base = Column(Text, nullable=False)
    query_normalizada = Column(Text, nullable=False)
    payload_json = Column(Text, nullable=False)
    hit_count = Column(Integer, nullable=False, server_default=text("0"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ==========================
# Tabela: address_telemetry
# ==========================
class AddressTelemetry(Base):
    __tablename__ = "address_telemetry"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_type = Column(Text, nullable=False)
    sub_base = Column(Text, nullable=True)
    motoboy_id = Column(Integer, nullable=True)
    query_hash = Column(Text, nullable=True)
    event_metadata = Column("metadata", JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ==========================
# Tabela: coleta_client_actions (PRD-020 — idempotência do lote)
# ==========================
class ColetaClientAction(Base):
    __tablename__ = "coleta_client_actions"
    __table_args__ = (
        UniqueConstraint(
            "sub_base",
            "client_action_id",
            name="uq_coleta_client_actions_sub_action",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    client_action_id = Column(Text, nullable=False)
    base = Column(Text, nullable=True)
    codigo = Column(Text, nullable=True)
    id_saida = Column(BigInteger, nullable=True)
    id_coleta = Column(BigInteger, nullable=True)
    id_execucao = Column(BigInteger, nullable=True)
    resultado_json = Column(Text, nullable=False)
    criada_em = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


# ==========================
# Tabela: mobile_telemetry_events (PRD-018)
# ==========================
class MobileTelemetryEvent(Base):
    __tablename__ = "mobile_telemetry_events"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    event_at = Column(DateTime(timezone=True), nullable=True)
    event_name = Column(Text, nullable=False)
    # Motoboy (role 4) preenche motoboy_id; staff/coletador preenche user_id.
    motoboy_id = Column(BigInteger, nullable=True)
    user_id = Column(BigInteger, nullable=True)
    sub_base = Column(Text, nullable=False)
    owner_id = Column(BigInteger, nullable=True)
    id_saida = Column(BigInteger, nullable=True)
    client_action_id = Column(Text, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    stage = Column(Text, nullable=True)
    app_version = Column(Text, nullable=True)
    platform = Column(Text, nullable=True)
    device_brand = Column(Text, nullable=True)
    device_manufacturer = Column(Text, nullable=True)
    device_model = Column(Text, nullable=True)
    os_name = Column(Text, nullable=True)
    os_version = Column(Text, nullable=True)
    android_api_level = Column(Integer, nullable=True)
    device_total_memory_mb = Column(Integer, nullable=True)
    cpu_arch = Column(Text, nullable=True)
    props_json = Column(JSON, nullable=True)


# ==========================
# Push notifications
# ==========================
class DevicePushToken(Base):
    __tablename__ = "device_push_tokens"
    __table_args__ = (UniqueConstraint("expo_push_token", name="uq_device_push_tokens_token"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=True)
    role = Column(Integer, nullable=False)
    sub_base = Column(Text, nullable=False)
    expo_push_token = Column(Text, nullable=False)
    platform = Column(Text, nullable=True)
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    criado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)
    atualizado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)


class NotifPrefs(Base):
    __tablename__ = "notif_prefs"
    __table_args__ = (UniqueConstraint("user_id", "sub_base", name="uq_notif_prefs_user_sub"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=True)
    sub_base = Column(Text, nullable=False)
    fechamento = Column(Boolean, nullable=False, server_default=text("true"))
    pacotes_atribuidos = Column(Boolean, nullable=False, server_default=text("true"))
    atraso_d1 = Column(Boolean, nullable=False, server_default=text("true"))
    avisos_base = Column(Boolean, nullable=False, server_default=text("true"))
    reconferir_saida = Column(Boolean, nullable=False, server_default=text("true"))
    criado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)
    atualizado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)


class PushDigest(Base):
    __tablename__ = "push_digest"
    __table_args__ = (
        UniqueConstraint(
            "motoboy_id",
            "sub_base",
            "tipo",
            "peer_key",
            name="uq_push_digest_motoboy_sub_tipo_peer",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=False)
    tipo = Column(Text, nullable=False)
    peer_key = Column(Text, nullable=False, server_default=text("''"))
    peer_label = Column(Text, nullable=True)
    count = Column(Integer, nullable=False, server_default=text("0"))
    last_codigo = Column(Text, nullable=True)
    flush_after = Column(DateTime(timezone=False), nullable=False)
    criado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)
    atualizado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)


class MotoboyRotaCargaEvento(Base):
    __tablename__ = "motoboy_rota_carga_eventos"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=False)
    id_saida = Column(BigInteger, nullable=True)
    codigo = Column(Text, nullable=True)
    tipo = Column(Text, nullable=False)
    sentido = Column(Text, nullable=False)
    peer_nome = Column(Text, nullable=True)
    peer_motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="SET NULL"), nullable=True)
    ator_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    ator_nome = Column(Text, nullable=True)
    criado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)


class PushEnvioLog(Base):
    __tablename__ = "push_envio_log"
    __table_args__ = (
        UniqueConstraint(
            "destinatario_tipo",
            "destinatario_id",
            "sub_base",
            "tipo",
            "chave_dedupe",
            name="uq_push_envio_log_dedupe",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    destinatario_tipo = Column(Text, nullable=False)
    destinatario_id = Column(BigInteger, nullable=False)
    sub_base = Column(Text, nullable=False)
    tipo = Column(Text, nullable=False)
    chave_dedupe = Column(Text, nullable=False)
    enviado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)


class MotoboyInboxItem(Base):
    __tablename__ = "motoboy_inbox_itens"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)
    titulo = Column(Text, nullable=False)
    mensagem = Column(Text, nullable=False)
    lido_em = Column(DateTime(timezone=False), nullable=True)
    ref_tipo = Column(Text, nullable=True)
    ref_id = Column(BigInteger, nullable=True)
    codigo = Column(Text, nullable=True)
    id_saida = Column(BigInteger, nullable=True)
    peer_nome = Column(Text, nullable=True)
    payload_json = Column(Text, nullable=True)
    criado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)


class StaffInboxItem(Base):
    __tablename__ = "staff_inbox_itens"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    sub_base = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)
    titulo = Column(Text, nullable=False)
    mensagem = Column(Text, nullable=False)
    lido_em = Column(DateTime(timezone=False), nullable=True)
    ref_tipo = Column(Text, nullable=True)
    ref_id = Column(BigInteger, nullable=True)
    codigo = Column(Text, nullable=True)
    id_saida = Column(BigInteger, nullable=True)
    payload_json = Column(Text, nullable=True)
    chave_dedupe = Column(Text, nullable=True)
    criado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)


class AvisoBase(Base):
    __tablename__ = "avisos_base"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    criado_por = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    titulo = Column(Text, nullable=False)
    mensagem = Column(Text, nullable=False)
    prioridade = Column(Text, nullable=False, server_default=text("'normal'"))
    criado_em = Column(DateTime(timezone=False), server_default=func.now(), nullable=False)

    destinatarios = relationship("AvisoDestinatario", back_populates="aviso", cascade="all, delete-orphan")


class AvisoDestinatario(Base):
    __tablename__ = "aviso_destinatarios"
    __table_args__ = (UniqueConstraint("aviso_id", "motoboy_id", name="uq_aviso_destinatario"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    aviso_id = Column(BigInteger, ForeignKey("avisos_base.id", ondelete="CASCADE"), nullable=False)
    motoboy_id = Column(BigInteger, ForeignKey("motoboys.id_motoboy", ondelete="CASCADE"), nullable=False)
    lido_em = Column(DateTime(timezone=False), nullable=True)

    aviso = relationship("AvisoBase", back_populates="destinatarios")


# ==========================
# Tabela: envio_proprio (snapshot de etiqueta)
# ==========================
class EnvioProprio(Base):
    __tablename__ = "envio_proprio"
    __table_args__ = (
        UniqueConstraint("codigo", name="uq_envio_proprio_codigo"),
        UniqueConstraint("id_saida", name="uq_envio_proprio_id_saida"),
    )

    id_envio = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    owner_id = Column(BigInteger, ForeignKey("owner.id_owner", ondelete="SET NULL"), nullable=True)
    id_saida = Column(BigInteger, nullable=True)
    codigo = Column(Text, nullable=False)
    origem_remetente = Column(Text, nullable=False)  # seller | manual
    id_base = Column(BigInteger, nullable=True)

    remetente_nome = Column(Text, nullable=False)
    remetente_telefone = Column(Text, nullable=True)
    remetente_cep = Column(Text, nullable=False)
    remetente_rua = Column(Text, nullable=False)
    remetente_numero = Column(Text, nullable=False)
    remetente_complemento = Column(Text, nullable=True)
    remetente_bairro = Column(Text, nullable=False)
    remetente_cidade = Column(Text, nullable=False)
    remetente_uf = Column(Text, nullable=False)

    dest_nome = Column(Text, nullable=False)
    dest_telefone = Column(Text, nullable=True)
    dest_cep = Column(Text, nullable=False)
    dest_rua = Column(Text, nullable=False)
    dest_numero = Column(Text, nullable=False)
    dest_complemento = Column(Text, nullable=True)
    dest_bairro = Column(Text, nullable=False)
    dest_cidade = Column(Text, nullable=False)
    dest_uf = Column(Text, nullable=False)

    peso_kg = Column(Numeric(10, 3), nullable=True)
    dimensoes = Column(Text, nullable=True)
    observacao = Column(Text, nullable=True)
    pedido_loja = Column(Text, nullable=True)

    owner_nome_exibicao = Column(Text, nullable=True)
    owner_slogan = Column(Text, nullable=True)
    logo_object_key_used = Column(Text, nullable=True)

    criado_por_user_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    origem_emissao = Column(Text, nullable=False, server_default=text("'staff'"))
    cancelado_at = Column(DateTime(timezone=False), nullable=True)
    cancelado_por = Column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"<EnvioProprio id_envio={self.id_envio} codigo={self.codigo!r} sub_base={self.sub_base!r}>"


class CoberturaRegiao(Base):
    __tablename__ = "cobertura_regiao"
    __table_args__ = (
        UniqueConstraint("sub_base", "nome", name="uq_cobertura_regiao_sub_nome"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    nome = Column(Text, nullable=False)
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    ordem = Column(Integer, nullable=False, server_default=text("0"))
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class CoberturaCepPrefixo(Base):
    __tablename__ = "cobertura_cep_prefixo"
    __table_args__ = (UniqueConstraint("sub_base", "prefixo", name="uq_cobertura_cep_sub_base_prefixo"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    prefixo = Column(Text, nullable=False)
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    id_regiao = Column(BigInteger, ForeignKey("cobertura_regiao.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


# ==========================
# Tabelas: base_repasse_fechamento (+itens) — A Pagar da base que entrega
# ==========================
class BaseRepasseFechamento(Base):
    __tablename__ = "base_repasse_fechamento"
    __table_args__ = (
        UniqueConstraint(
            "sub_base", "id_base", "periodo_inicio", "periodo_fim",
            name="uq_base_repasse_fechamento_periodo",
        ),
    )

    id_fechamento = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    id_base = Column(BigInteger, ForeignKey("base.id_base", ondelete="RESTRICT"), nullable=False)
    base = Column(Text, nullable=False)
    periodo_inicio = Column(Date, nullable=False)
    periodo_fim = Column(Date, nullable=False)
    valor_base = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    valor_adicao = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    motivo_adicao = Column(Text, nullable=True)
    valor_subtracao = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    motivo_subtracao = Column(Text, nullable=True)
    valor_final = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))
    status = Column(Text, nullable=False, server_default=text("'GERADO'"))
    preco_snapshot = Column(JSON, nullable=False, server_default=text("'{}'::jsonb"))
    criado_em = Column(DateTime(timezone=False), server_default=func.now())
    pago_em = Column(DateTime(timezone=False), nullable=True)
    pago_por = Column(Text, nullable=True)

    itens = relationship(
        "BaseRepasseFechamentoItem", back_populates="fechamento", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return (
            f"<BaseRepasseFechamento id_fechamento={self.id_fechamento} "
            f"id_base={self.id_base} status={self.status!r}>"
        )


class BaseRepasseFechamentoItem(Base):
    __tablename__ = "base_repasse_fechamento_itens"
    __table_args__ = (
        UniqueConstraint("id_fechamento", "data", name="uq_base_repasse_fechamento_item_data"),
    )

    id_item = Column(BigInteger, primary_key=True, autoincrement=True)
    id_fechamento = Column(
        BigInteger,
        ForeignKey("base_repasse_fechamento.id_fechamento", ondelete="CASCADE"),
        nullable=False,
    )
    data = Column(Date, nullable=False)
    shopee = Column(Integer, nullable=False, server_default=text("0"))
    ml = Column(Integer, nullable=False, server_default=text("0"))
    avulso = Column(Integer, nullable=False, server_default=text("0"))
    cancelados = Column(Integer, nullable=False, server_default=text("0"))
    valor_dia = Column(Numeric(12, 2), nullable=False, server_default=text("0.00"))

    fechamento = relationship("BaseRepasseFechamento", back_populates="itens")


class SellerPortalAccess(Base):
    __tablename__ = "seller_portal_access"
    __table_args__ = (
        UniqueConstraint("login", name="uq_seller_portal_login"),
        UniqueConstraint("sub_base", "login", name="uq_seller_portal_sub_base_login"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    sub_base = Column(Text, nullable=False)
    id_base = Column(BigInteger, ForeignKey("base.id_base", ondelete="CASCADE"), nullable=False)
    login = Column(Text, nullable=False)
    password_hash = Column(Text, nullable=False)
    ativo = Column(Boolean, nullable=False, server_default=text("true"))
    must_change_password = Column(Boolean, nullable=False, server_default=text("true"))
    criado_por_user_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())
    last_login_at = Column(DateTime(timezone=False), nullable=True)


# ==========================
# Pesquisa de satisfação (PRD-021)
# ==========================
class PesquisaResposta(Base):
    __tablename__ = "pesquisa_resposta"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    campanha_codigo = Column(Text, nullable=False)
    questionario_versao = Column(Text, nullable=False)
    perfil = Column(Text, nullable=False)
    respostas = Column(JSON, nullable=False)
    nps = Column(Integer, nullable=True)
    nps_faixa = Column(Text, nullable=True)
    csat = Column(Text, nullable=True)
    sistema_operacional = Column(Text, nullable=True)
    reenvio = Column(Boolean, nullable=False, server_default=text("false"))
    browser_token_hash = Column(Text, nullable=True)
    ip_origem = Column(Text, nullable=True)
    aceite_privacidade_em = Column(DateTime(timezone=False), nullable=False)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


class PesquisaBetaContato(Base):
    __tablename__ = "pesquisa_beta_contato"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    resposta_id = Column(BigInteger, ForeignKey("pesquisa_resposta.id", ondelete="SET NULL"), nullable=True)
    campanha_codigo = Column(Text, nullable=False)
    perfil = Column(Text, nullable=False)
    whatsapp = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=False), nullable=False, server_default=func.now())


# Hub de Integrações (tabelas novas; flags desligadas até o rollout)
from hub_models import (  # noqa: E402,F401
    HubScanAudit,
    HubShipment,
    IntegrationAccount,
    IntegrationAuthEvent,
    IntegrationCommercialLink,
    IntegrationCoverageEvent,
    IntegrationCoverageRange,
    IntegrationCredential,
)
