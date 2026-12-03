-- 046: El borrador por título (ai_analysis_runs) no debe quedar bloqueado por un
-- trabajo documental durable atascado (queued/needs_review/…).
-- Sigue protegiendo document_runs, github y acabados de runs documentales.
BEGIN;
SET LOCAL ROLE eliot_migrator;

CREATE OR REPLACE FUNCTION eliot.allow_title_draft_with_durable_v1()
RETURNS boolean LANGUAGE sql IMMUTABLE AS $$ SELECT true $$;

CREATE OR REPLACE FUNCTION eliot.guard_durable_document_job() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,eliot AS $fn$
BEGIN
  -- Borrador de título (analysis_draft_v1): independiente de la cola documental.
  IF TG_TABLE_NAME = 'ai_analysis_runs' THEN
    RETURN NEW;
  END IF;
  PERFORM 1 FROM eliot.ai_tasks WHERE organization_id=NEW.organization_id AND id=NEW.task_id FOR UPDATE;
  IF EXISTS(SELECT 1 FROM eliot.ai_document_jobs j
   WHERE j.organization_id=NEW.organization_id AND j.task_id=NEW.task_id
   AND j.state IN ('queued','claimed','source_verified','provider_started','needs_review')) THEN
   RAISE EXCEPTION 'Task has a durable execution' USING ERRCODE='55000'; END IF;
  RETURN NEW;
END
$fn$;

COMMIT;
