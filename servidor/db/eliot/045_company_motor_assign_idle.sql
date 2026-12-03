-- 045: Datos de empresa coherentes con el borrador automático.
-- 1) Motor IA ON para toda empresa del holding que aún no tenga fila (sin pisar un OFF explícito).
-- 2) Trabajadores inactive con tarea pending → idle (el claim exige idle).
-- 3) Al asignar, si el agente está inactive pasa a idle.
-- 4) Lista SECURITY DEFINER de orgs con motor ON (el worker documental no puede escanear la tabla RLS).
BEGIN;
SET LOCAL ROLE eliot_migrator;

CREATE OR REPLACE FUNCTION eliot.company_motor_assign_idle_v1()
RETURNS boolean LANGUAGE sql IMMUTABLE AS $$ SELECT true $$;

-- Empresas del holding sin fila de motor: encendido (mismo default que el alta 044).
INSERT INTO eliot.organization_ai_motor(organization_id,enabled,updated_by)
SELECT c.organization_id, true, c.created_by
FROM eliot.holding_companies c
WHERE NOT EXISTS (
  SELECT 1 FROM eliot.retired_companies r WHERE r.organization_id=c.organization_id
)
AND NOT EXISTS (
  SELECT 1 FROM eliot.organization_ai_motor m WHERE m.organization_id=c.organization_id
)
ON CONFLICT (organization_id) DO NOTHING;

-- Encargos pending ya asignados: el agente tiene que poder reclamar el borrador.
UPDATE eliot.ai_workers w
SET operating_state='idle'
FROM eliot.ai_tasks t
WHERE t.organization_id=w.organization_id
  AND t.assignee_worker_id=w.id
  AND t.status='pending'
  AND w.operating_state='inactive';

CREATE OR REPLACE FUNCTION eliot.list_motor_enabled_organizations()
RETURNS TABLE(organization_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,eliot
AS $fn$
 SELECT m.organization_id
 FROM eliot.organization_ai_motor m
 WHERE m.enabled IS TRUE
   AND NOT EXISTS (
     SELECT 1 FROM eliot.retired_companies r WHERE r.organization_id=m.organization_id
   )
$fn$;

CREATE OR REPLACE FUNCTION eliot.owner_assign_task(
  p_org uuid, p_task uuid, p_worker uuid, p_action_key uuid
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, eliot
AS $fn$
DECLARE
  v_sub text := NULLIF(current_setting('app.verified_subject', true), '');
  v_actor uuid;
  v_task record;
  v_worker_name text;
  v_worker_state text;
  v_message text;
  v_type text;
  v_previous record;
BEGIN
  SELECT u.id INTO v_actor
  FROM eliot.organization_memberships m
  JOIN eliot.users u ON u.id=m.user_id
  WHERE u.external_subject=v_sub
    AND m.organization_id=p_org
    AND m.status='active' AND m.role='owner';
  IF v_actor IS NULL THEN
    RAISE EXCEPTION 'Not authorized' USING ERRCODE='42501';
  END IF;
  IF p_action_key IS NULL THEN
    RAISE EXCEPTION 'Idempotency key required' USING ERRCODE='22023';
  END IF;
  SELECT id,department_id,assignee_worker_id,status INTO v_task
    FROM eliot.ai_tasks WHERE organization_id=p_org AND id=p_task FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Task not found' USING ERRCODE='22023';
  END IF;

  IF p_worker IS NOT NULL THEN
    SELECT display_name,operating_state INTO v_worker_name,v_worker_state
    FROM eliot.ai_workers
    WHERE id=p_worker AND organization_id=p_org
      AND department_id=v_task.department_id
    FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'Worker not in authorized task department' USING ERRCODE='22023';
    END IF;
    v_type := 'assigned';
    v_message := 'Owner assigned AI worker: ' || v_worker_name;
  ELSE
    v_type := 'reported';
    v_message := 'Owner unassigned AI worker';
  END IF;

  SELECT e.event_type,e.worker_id,e.message INTO v_previous
  FROM eliot.ai_task_events e
  WHERE e.organization_id=p_org AND e.task_id=p_task
    AND e.action_key=p_action_key;
  IF FOUND THEN
    IF v_previous.event_type IS DISTINCT FROM v_type
       OR v_previous.worker_id IS DISTINCT FROM p_worker
       OR v_previous.message IS DISTINCT FROM v_message THEN
       RAISE EXCEPTION 'Conflicting retry' USING ERRCODE='22023';
    END IF;
    RETURN v_previous.worker_id;
  END IF;

  IF v_task.status NOT IN ('pending','blocked') THEN
    RAISE EXCEPTION 'Task not reassignable in its current state' USING ERRCODE='22023';
  END IF;
  IF v_task.assignee_worker_id IS NOT DISTINCT FROM p_worker THEN
    RAISE EXCEPTION 'No assignment change' USING ERRCODE='22023';
  END IF;

  -- Asignar implica dejar al agente listo para el borrador (claim exige idle).
  IF p_worker IS NOT NULL AND v_worker_state='inactive' THEN
    UPDATE eliot.ai_workers SET operating_state='idle'
     WHERE organization_id=p_org AND id=p_worker AND operating_state='inactive';
    INSERT INTO eliot.ai_worker_state_events(
      organization_id,worker_id,actor_user_id,previous_state,new_state,action_key
    ) VALUES(p_org,p_worker,v_actor,'inactive','idle',p_action_key)
    ON CONFLICT DO NOTHING;
  END IF;

  UPDATE eliot.ai_tasks SET assignee_worker_id=p_worker, updated_at=now()
  WHERE organization_id=p_org AND id=p_task;
  INSERT INTO eliot.ai_task_events(
    organization_id,task_id,worker_id,event_type,message,action_key
  ) VALUES(p_org,p_task,p_worker,v_type,v_message,p_action_key);
  RETURN p_worker;
END
$fn$;

-- Autorizar borrador: si el agente sigue inactive, pásalo a idle (mismo gesto del dueño).
CREATE OR REPLACE FUNCTION eliot.owner_approve_analysis_draft(
 p_org uuid,p_task uuid,p_worker uuid,p_key uuid
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,eliot
AS $fn$
DECLARE
 v_subject text := NULLIF(current_setting('app.verified_subject',true),'');
 v_actor uuid;
 v_task record;
 v_state text;
 v_saved record;
 v_id uuid;
BEGIN
 SELECT u.id INTO v_actor
 FROM eliot.organization_memberships m
 JOIN eliot.users u ON u.id=m.user_id
 WHERE m.organization_id=p_org AND m.status='active' AND m.role='owner'
   AND u.external_subject=v_subject;
 IF v_actor IS NULL THEN
   RAISE EXCEPTION 'Not authorized' USING ERRCODE='42501';
 END IF;
 IF p_key IS NULL OR p_worker IS NULL THEN
   RAISE EXCEPTION 'Worker and request key required' USING ERRCODE='22023';
 END IF;

 SELECT id,department_id,assignee_worker_id,status INTO v_task
 FROM eliot.ai_tasks WHERE organization_id=p_org AND id=p_task FOR UPDATE;
 IF NOT FOUND THEN
   RAISE EXCEPTION 'Task not found' USING ERRCODE='22023';
 END IF;

 SELECT id,task_id,worker_id,approved_by INTO v_saved
 FROM eliot.ai_execution_approvals
 WHERE organization_id=p_org AND action_key=p_key;
 IF FOUND THEN
   IF v_saved.task_id IS DISTINCT FROM p_task
      OR v_saved.worker_id IS DISTINCT FROM p_worker
      OR v_saved.approved_by IS DISTINCT FROM v_actor THEN
      RAISE EXCEPTION 'Conflicting approval retry' USING ERRCODE='22023';
   END IF;
   RETURN v_saved.id;
 END IF;

 IF v_task.status<>'pending'
    OR v_task.assignee_worker_id IS DISTINCT FROM p_worker THEN
   RAISE EXCEPTION 'Task must be pending and assigned to selected worker'
     USING ERRCODE='22023';
 END IF;
 SELECT operating_state INTO v_state
 FROM eliot.ai_workers
 WHERE organization_id=p_org AND id=p_worker
  AND department_id=v_task.department_id FOR UPDATE;
 IF NOT FOUND THEN
   RAISE EXCEPTION 'Assigned worker must be available' USING ERRCODE='22023';
 END IF;
 IF v_state='inactive' THEN
   UPDATE eliot.ai_workers SET operating_state='idle'
    WHERE organization_id=p_org AND id=p_worker AND operating_state='inactive';
   INSERT INTO eliot.ai_worker_state_events(
     organization_id,worker_id,actor_user_id,previous_state,new_state,action_key
   ) VALUES(p_org,p_worker,v_actor,'inactive','idle',p_key)
   ON CONFLICT DO NOTHING;
   v_state:='idle';
 END IF;
 IF v_state<>'idle' THEN
   RAISE EXCEPTION 'Assigned worker must be available' USING ERRCODE='22023';
 END IF;

 UPDATE eliot.ai_execution_approvals
 SET state='expired'
 WHERE organization_id=p_org AND task_id=p_task AND state='approved'
   AND expires_at<=now();

 IF EXISTS(
   SELECT 1 FROM eliot.ai_execution_approvals
   WHERE organization_id=p_org AND task_id=p_task AND state='approved'
     AND expires_at > now()
 ) THEN
   RAISE EXCEPTION 'An unexpired approval already exists for this task'
     USING ERRCODE='22023';
 END IF;

 INSERT INTO eliot.ai_execution_approvals(
  organization_id,task_id,worker_id,approved_by,action_key
 ) VALUES(p_org,p_task,p_worker,v_actor,p_key)
 RETURNING id INTO v_id;

 INSERT INTO eliot.ai_task_events(
  organization_id,task_id,worker_id,event_type,message,action_key
 ) VALUES(
  p_org,p_task,p_worker,'reported',
  'Owner approved one analysis draft, expiring in 15 minutes; no execution started',
  p_key
 );
 RETURN v_id;
END
$fn$;

REVOKE ALL ON FUNCTION eliot.list_motor_enabled_organizations() FROM PUBLIC;
REVOKE ALL ON FUNCTION eliot.owner_assign_task(uuid,uuid,uuid,uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION eliot.owner_approve_analysis_draft(uuid,uuid,uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION eliot.list_motor_enabled_organizations() TO eliot_identity,eliot_execution_worker;
GRANT EXECUTE ON FUNCTION eliot.owner_assign_task(uuid,uuid,uuid,uuid) TO eliot_identity;
GRANT EXECUTE ON FUNCTION eliot.owner_approve_analysis_draft(uuid,uuid,uuid,uuid) TO eliot_identity;
COMMIT;
