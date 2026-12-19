"""Организации, фактические расходы и переговоры по обращениям, Refs #1047.

Новые таблицы без обратного заполнения. Срок производных данных ограничен заявкой.
При наличии записей сохранить 0101 и выпустить исправление с поддержкой этой ревизии.
"""
from alembic import op

revision = "0101"
down_revision = "0100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE finance.organization (
        id UUID PRIMARY KEY,
        label VARCHAR(48) NOT NULL,
        label_key VARCHAR(48) NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        CONSTRAINT uq_organization_label_key UNIQUE (label_key),
        CONSTRAINT ck_organization_label CHECK (length(btrim(label)) BETWEEN 2 AND 48)
    )
    """)
    op.execute("""
    CREATE TABLE finance.organization_link (
        id UUID PRIMARY KEY,
        organization_id UUID NOT NULL REFERENCES finance.organization(id) ON DELETE RESTRICT,
        client_id UUID NOT NULL REFERENCES public.client(id) ON DELETE CASCADE,
        started_at TIMESTAMPTZ NOT NULL,
        ended_at TIMESTAMPTZ,
        CONSTRAINT ck_organization_link_interval CHECK (ended_at IS NULL OR ended_at > started_at)
    )
    """)
    op.execute("""
    CREATE UNIQUE INDEX ux_organization_link_current ON finance.organization_link (client_id) WHERE ended_at IS NULL
    """)
    op.execute("""
    CREATE INDEX ix_organization_link_history ON finance.organization_link (client_id, started_at)
    """)
    op.execute("""
    CREATE INDEX ix_organization_link_group ON finance.organization_link (organization_id)
    """)
    op.execute("""
    CREATE TABLE finance.site_cost (
        id UUID PRIMARY KEY,
        client_id UUID REFERENCES client(id) ON DELETE CASCADE,
        fin_transaction_id UUID REFERENCES finance.fin_transaction(id) ON DELETE RESTRICT,
        operation_hash VARCHAR(64) NOT NULL,
        kind VARCHAR(20) NOT NULL,
        occurred_on DATE NOT NULL,
        amount_minor BIGINT NOT NULL,
        currency VARCHAR(3) NOT NULL DEFAULT 'RUB',
        model_name VARCHAR(80),
        tokens_in INTEGER,
        tokens_out INTEGER,
        created_at TIMESTAMPTZ NOT NULL,
        voided_at TIMESTAMPTZ,
        CONSTRAINT uq_site_cost_operation UNIQUE (operation_hash),
        CONSTRAINT ck_site_cost_amount CHECK (amount_minor BETWEEN 1 AND 1000000000000 AND currency = 'RUB'),
        CONSTRAINT ck_site_cost_kind CHECK (kind IN ('generation','revision','planning','acquisition','work','claude')),
        CONSTRAINT ck_site_cost_scope CHECK ((kind = 'claude') = (client_id IS NULL)),
        CONSTRAINT ck_site_cost_usage CHECK (
            (kind IN ('generation','revision','planning') AND model_name IS NOT NULL)
            OR (kind IN ('acquisition','work','claude') AND model_name IS NULL
                AND tokens_in IS NULL AND tokens_out IS NULL)
        ),
        CONSTRAINT ck_site_cost_tokens CHECK (tokens_in >= 0 AND tokens_out >= 0)
    )
    """)
    op.execute("""
    CREATE UNIQUE INDEX ux_site_cost_transaction ON finance.site_cost(fin_transaction_id)
        WHERE voided_at IS NULL AND fin_transaction_id IS NOT NULL
    """)
    op.execute("""
    CREATE INDEX ix_site_cost_date ON finance.site_cost(occurred_on)
    """)
    op.execute("""
    CREATE INDEX ix_site_cost_client ON finance.site_cost(client_id)
    """)
    op.execute("""
    CREATE TABLE audit_proposal (
        id uuid PRIMARY KEY,
        audit_report_id uuid NOT NULL REFERENCES audit_report (id) ON DELETE CASCADE,
        version integer NOT NULL,
        source jsonb NOT NULL,
        content jsonb NOT NULL,
        created_at timestamp with time zone NOT NULL,
        author varchar(200) NOT NULL,
        approved_at timestamp with time zone,
        approved_by varchar(200),
        CONSTRAINT uq_audit_proposal_report_version UNIQUE (audit_report_id, version),
        CONSTRAINT ck_audit_proposal_version CHECK (version > 0),
        CONSTRAINT ck_audit_proposal_approval CHECK ((approved_at IS NULL) = (approved_by IS NULL))
    )
    """)
    op.execute("""
    CREATE FUNCTION audit_proposal_prevent_changes() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF OLD.approved_at IS NOT NULL OR NEW.approved_at IS NULL
           OR ROW(NEW.id, NEW.audit_report_id, NEW.version, NEW.source, NEW.content, NEW.created_at, NEW.author)
              IS DISTINCT FROM
              ROW(OLD.id, OLD.audit_report_id, OLD.version, OLD.source, OLD.content, OLD.created_at, OLD.author) THEN
            RAISE EXCEPTION 'Недопустимое изменение версии предложения';
        END IF;
        RETURN NEW;
    END;
    $$
    """)
    op.execute("""
    CREATE TRIGGER audit_proposal_prevent_changes
        BEFORE UPDATE ON audit_proposal
        FOR EACH ROW EXECUTE FUNCTION audit_proposal_prevent_changes()
    """)
    op.execute("""
    CREATE TABLE finance.lead_credit (
        id BIGSERIAL PRIMARY KEY,
        client_id uuid NOT NULL REFERENCES client(id) ON DELETE CASCADE,
        payment_id uuid NOT NULL REFERENCES finance.client_payment(id) ON DELETE CASCADE,
        report_id uuid NOT NULL REFERENCES audit_report(id) ON DELETE CASCADE,
        linked_at timestamptz NOT NULL,
        actor_id uuid REFERENCES app_user(id) ON DELETE SET NULL,
        reason varchar(16) NOT NULL,
        active boolean NOT NULL,
        created_at timestamptz NOT NULL,
        CONSTRAINT ck_lead_credit_reason CHECK (reason IN ('confirmed','correction','same_day','withdrawn'))
    )
    """)
    op.execute("""
    CREATE UNIQUE INDEX ux_lead_credit_active ON finance.lead_credit(payment_id) WHERE active
    """)
    op.execute("""
    CREATE INDEX ix_lead_credit_report ON finance.lead_credit(report_id)
    """)
    op.execute("""
    CREATE TABLE sales_event (
        id BIGSERIAL PRIMARY KEY,
        report_id UUID NOT NULL REFERENCES audit_report(id) ON DELETE CASCADE,
        actor_id UUID REFERENCES app_user(id) ON DELETE SET NULL,
        owner_id UUID REFERENCES app_user(id) ON DELETE SET NULL,
        client_id UUID REFERENCES client(id) ON DELETE SET NULL,
        linked_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL,
        kind VARCHAR(12) NOT NULL,
        next_on DATE,
        result VARCHAR(20),
        reason VARCHAR(20),
        CONSTRAINT ck_sales_kind CHECK (kind IN ('start','finish','plan','contact','link','unlink')),
        CONSTRAINT ck_sales_result CHECK (result IS NULL OR
                 result IN ('no_answer','callback','interested','report_sent','declined')),
        CONSTRAINT ck_sales_reason CHECK (reason IS NULL OR
                 reason IN ('budget','timing','no_need','other_supplier','not_given')),
        CONSTRAINT ck_sales_declined CHECK ((result IS NOT DISTINCT FROM 'declined') = (reason IS NOT NULL))
    )
    """)
    op.execute("""
    CREATE INDEX ix_sales_report_event ON sales_event(report_id, id)
    """)
    op.execute("""
    CREATE INDEX ix_sales_client ON sales_event(client_id)
    """)
    op.execute("""
    CREATE FUNCTION erase_audit_lead_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        DELETE FROM finance.lead_credit WHERE report_id = OLD.id;
        DELETE FROM audit_proposal WHERE audit_report_id = OLD.id;
        DELETE FROM sales_event WHERE report_id = OLD.id;
        RETURN NEW;
    END;
    $$
    """)
    op.execute("""
    CREATE TRIGGER audit_lead_history_reset AFTER UPDATE OF lead_at ON audit_report
        FOR EACH ROW WHEN (OLD.lead_at IS NOT NULL AND NEW.lead_at IS DISTINCT FROM OLD.lead_at)
        EXECUTE FUNCTION erase_audit_lead_history()
    """)


def downgrade() -> None:
    op.execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM finance.organization) OR EXISTS (SELECT 1 FROM finance.organization_link)
            OR EXISTS (SELECT 1 FROM finance.site_cost) OR EXISTS (SELECT 1 FROM finance.lead_credit)
            OR EXISTS (SELECT 1 FROM sales_event) OR EXISTS (SELECT 1 FROM audit_proposal) THEN
            RAISE EXCEPTION 'Есть сохраненные данные. Сохраните 0101 и выпустите исправление с поддержкой этой ревизии';
        END IF;
    END $$
    """)
    op.execute("""
    DROP TRIGGER audit_lead_history_reset ON audit_report
    """)
    op.execute("""
    DROP FUNCTION erase_audit_lead_history()
    """)
    op.execute("""
    DROP TABLE sales_event
    """)
    op.execute("""
    DROP TABLE finance.lead_credit
    """)
    op.execute("""
    DROP TABLE audit_proposal
    """)
    op.execute("""
    DROP FUNCTION audit_proposal_prevent_changes()
    """)
    op.execute("""
    DROP TABLE finance.site_cost
    """)
    op.execute("""
    DROP TABLE finance.organization_link
    """)
    op.execute("""
    DROP TABLE finance.organization
    """)
