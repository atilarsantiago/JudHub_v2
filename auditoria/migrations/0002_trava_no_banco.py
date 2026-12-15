"""O próprio banco recusa alterar ou apagar registros de auditoria (PostgreSQL e SQLite)."""
from django.db import migrations

SQL = """
CREATE OR REPLACE FUNCTION judhub_auditoria_imutavel() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'O registro de auditoria nao pode ser alterado nem apagado';
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS judhub_auditoria_imutavel ON auditoria_registroauditoria;
CREATE TRIGGER judhub_auditoria_imutavel BEFORE UPDATE OR DELETE ON auditoria_registroauditoria
  FOR EACH ROW EXECUTE FUNCTION judhub_auditoria_imutavel();
DROP TRIGGER IF EXISTS judhub_auditoria_sem_truncate ON auditoria_registroauditoria;
CREATE TRIGGER judhub_auditoria_sem_truncate BEFORE TRUNCATE ON auditoria_registroauditoria
  FOR EACH STATEMENT EXECUTE FUNCTION judhub_auditoria_imutavel();
"""

SQL_SQLITE = [
    """CREATE TRIGGER IF NOT EXISTS judhub_auditoria_sem_update BEFORE UPDATE ON auditoria_registroauditoria
       BEGIN SELECT RAISE(ABORT, 'O registro de auditoria nao pode ser alterado'); END;""",
    """CREATE TRIGGER IF NOT EXISTS judhub_auditoria_sem_delete BEFORE DELETE ON auditoria_registroauditoria
       BEGIN SELECT RAISE(ABORT, 'O registro de auditoria nao pode ser apagado'); END;""",
]


def travar(apps, schema_editor):
    # Limite conhecido: quem tem a senha do próprio banco consegue tirar a trava; por isso a senha fica só no .env da máquina.
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(SQL)
    elif schema_editor.connection.vendor == "sqlite":
        for comando in SQL_SQLITE:
            schema_editor.execute(comando)


class Migration(migrations.Migration):
    dependencies = [("auditoria", "0001_initial")]
    operations = [migrations.RunPython(travar, migrations.RunPython.noop)]
