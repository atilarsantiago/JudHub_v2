r"""Configuração do JudHub.

Tudo o que é sensível ou muda de máquina para máquina vem do arquivo de configuração da máquina, que fica FORA
da pasta do código (padrão: C:\JudHub\dados\.env; outro lugar só pela variável JUDHUB_ARQUIVO_CONFIG).
Assim ele não tem como ir para o GitHub. Veja .env.exemplo para a lista de variáveis.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _carregar_env(caminho: Path) -> None:
    """Lê o arquivo de configuração (CHAVE=valor por linha) sem depender de biblioteca externa."""
    if not caminho.exists():
        return
    for linha in caminho.read_text(encoding="utf-8-sig").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        os.environ.setdefault(chave.strip(), valor.strip().strip('"').strip("'"))


# Regra de segredos: nenhum arquivo de configuração pode ficar dentro da pasta do código.
_proibidos = []
for _raiz, _pastas, _arquivos in os.walk(BASE_DIR):
    _pastas[:] = [d for d in _pastas if d not in {".git", ".venv", "venv", "node_modules", "__pycache__"}]
    _proibidos += [str(Path(_raiz, a).relative_to(BASE_DIR)) for a in _arquivos
                   if (a.lower().startswith(".env") and a.lower() != ".env.exemplo") or a.lower().endswith(".env")]
if _proibidos:
    raise RuntimeError(
        f"Arquivo de configuração dentro da pasta do código ({', '.join(_proibidos)}). Mova para "
        f"{BASE_DIR.parent / 'dados' / '.env'} (o instalador faz isso). Segredos nunca ficam junto do código."
    )
ARQUIVO_CONFIG = Path(os.environ.get("JUDHUB_ARQUIVO_CONFIG", BASE_DIR.parent / "dados" / ".env")).resolve()
if ARQUIVO_CONFIG.is_relative_to(BASE_DIR):
    raise RuntimeError("JUDHUB_ARQUIVO_CONFIG não pode apontar para dentro da pasta do código.")
_carregar_env(ARQUIVO_CONFIG)


def env(chave: str, padrao: str | None = None) -> str:
    valor = os.environ.get(chave, padrao)
    if valor is None:
        raise RuntimeError(f"Falta a variável {chave} em {ARQUIVO_CONFIG} (veja .env.exemplo).")
    return valor


def env_bool(chave: str, padrao: bool = False) -> bool:
    return env(chave, "1" if padrao else "0").lower() in ("1", "true", "sim", "yes")


SECRET_KEY = env("JUDHUB_CHAVE_SECRETA")
DEBUG = env_bool("JUDHUB_DEBUG", False)
ALLOWED_HOSTS = [h.strip() for h in env("JUDHUB_ENDERECOS", "127.0.0.1,localhost").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in env("JUDHUB_ORIGENS_CONFIAVEIS", "").split(",") if o.strip()]

# Pastas de dados: sempre FORA da pasta do código
PASTA_DADOS = Path(env("JUDHUB_PASTA_DADOS", r"C:\JudHub\dados"))
PASTA_BASES_CONSOLIDADAS = Path(env("JUDHUB_PASTA_BASES", r"C:\00_DADOS_JUDICIALIZACAO"))
# área de trabalho das fontes (cópias das bases e conversão): C:\JudHub\dados\consolidacao. Quando já tem bases prontas
# (o agendador copiou e converteu as fontes), o motor lê dali; senão, das bases prontas da consolidação.
AREA_FONTES = PASTA_DADOS / "consolidacao"
# exportações do Pulso (casos-abertos-completo.csv e base-obrigacoes-*.csv), para a lista de processos x bases
PASTA_PULSO = Path(env("JUDHUB_PASTA_PULSO", str(PASTA_DADOS / "pulso")))
# histórico do painel de auditoria (arquivo historico.csv.gz ou a pasta dele; usa o mais recente da pasta)
HISTORICO_PAINEL = Path(env("JUDHUB_HISTORICO_PAINEL", "") or Path.home() / "Downloads" / "Painel Judicializacao")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "contas",
    "auditoria",
    "motor",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.auth.middleware.LoginRequiredMiddleware",  # toda página exige login, salvo as marcadas como públicas
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "judhub.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "judhub.wsgi.application"

# Banco: PostgreSQL (padrão do plano). SQLite só como partida provisória, se o PostgreSQL ainda não estiver instalado.
if env("JUDHUB_BANCO", "postgres") == "sqlite":
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": PASTA_DADOS / "judhub.sqlite3"}}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("JUDHUB_BANCO_NOME", "judhub"),
            "USER": env("JUDHUB_BANCO_USUARIO", "judhub"),
            "PASSWORD": env("JUDHUB_BANCO_SENHA"),
            "HOST": env("JUDHUB_BANCO_ENDERECO", "127.0.0.1"),
            "PORT": env("JUDHUB_BANCO_PORTA", "5432"),
        }
    }

# Senha: mínimo de 8 caracteres (letras, números ou símbolos), sem outras exigências. Decisão de 15/12/2026.
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
]

LOGIN_URL = "contas:entrar"
LOGIN_REDIRECT_URL = "inicio"
LOGOUT_REDIRECT_URL = "contas:entrar"

# Sessão expira depois de 12 horas sem uso
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

# Bloqueio temporário depois de 5 senhas erradas seguidas
CONTAS_MAX_TENTATIVAS = int(env("JUDHUB_MAX_TENTATIVAS", "5"))
CONTAS_MINUTOS_BLOQUEIO = int(env("JUDHUB_MINUTOS_BLOQUEIO", "15"))

# Com acesso externo (https), ligar JUDHUB_HTTPS=1 no .env
if env_bool("JUDHUB_HTTPS", False):
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
    SECURE_CONTENT_TYPE_NOSNIFF = True

X_FRAME_OPTIONS = "DENY"

LANGUAGE_CODE = "pt-br"
TIME_ZONE = "America/Sao_Paulo"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = PASTA_DADOS / "static"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
