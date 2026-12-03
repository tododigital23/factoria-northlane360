-- 044: Motor IA activable por empresa (flag en BD). Sustituye la allowlist manual de UUIDs
-- en Railway como vía normal; ELIOT_OPENAI_ALLOWED_ORGANIZATIONS sigue valiendo como compat.
-- Aplicar UNA vez como administrador DESPUÉS de 043, tras pasar el pipeline PG desechable.
--
-- * Plataforma (keys OpenAI / ejecutor) sigue en el entorno. Este flag solo dice si ESTA empresa
--   puede usar el borrador / auto-análisis.
-- * Solo el propietario enciende y apaga. Las empresas nuevas salen activadas al provisionar.
-- * Seed: Netplayer y Digitalhosting quedan enabled=true si existen.
BEGIN;
SET LOCAL ROLE eliot_migrator;

CREATE TABLE eliot.organization_ai_motor (
 organization_id uuid PRIMARY KEY REFERENCES eliot.organizations(id),
 enabled boolean NOT NULL DEFAULT true,
 updated_by uuid REFERENCES eliot.users(id),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
ALTER TABLE eliot.organization_ai_motor ENABLE ROW LEVEL SECURITY;
ALTER TABLE eliot.organization_ai_motor FORCE ROW LEVEL SECURITY;
CREATE POLICY migrator_organization_ai_motor ON eliot.organization_ai_motor
 FOR ALL TO eliot_migrator USING(true) WITH CHECK(true);

-- Trabajador / ejecutor: ¿está el motor encendido para esta empresa? Sin fila = apagado.
CREATE FUNCTION eliot.organization_ai_motor_enabled(p_org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,eliot AS $fn$
 SELECT COALESCE((SELECT m.enabled FROM eliot.organization_ai_motor m WHERE m.organization_id=p_org),false)
$fn$;

-- Cualquier miembro activo ve el estado del motor de su empresa.
CREATE FUNCTION eliot.my_organization_ai_motor(p_org uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,eliot AS $fn$
DECLARE v_enabled boolean; v_at timestamptz;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM eliot.organization_memberships m JOIN eliot.users u ON u.id=m.user_id
  WHERE m.organization_id=p_org AND m.status='active'
  AND u.external_subject=NULLIF(current_setting('app.verified_subject',true),'')) THEN
  RAISE EXCEPTION 'Not authorized' USING ERRCODE='42501';
 END IF;
 SELECT m.enabled,m.updated_at INTO v_enabled,v_at FROM eliot.organization_ai_motor m WHERE m.organization_id=p_org;
 RETURN jsonb_build_object('organization_id',p_org,'enabled',COALESCE(v_enabled,false),'updated_at',v_at);
END $fn$;

CREATE FUNCTION eliot.owner_set_organization_ai_motor(p_org uuid,p_enabled boolean) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,eliot AS $fn$
DECLARE actor uuid; v_prev boolean; v_changed boolean:=false;
BEGIN
 actor:=eliot.company_owner_actor(p_org);
 IF actor IS NULL THEN RAISE EXCEPTION 'Not authorized' USING ERRCODE='42501'; END IF;
 IF p_enabled IS NULL THEN RAISE EXCEPTION 'Missing value' USING ERRCODE='22023'; END IF;
 PERFORM 1 FROM eliot.organizations WHERE id=p_org FOR UPDATE;
 SELECT enabled INTO v_prev FROM eliot.organization_ai_motor WHERE organization_id=p_org;
 IF NOT FOUND THEN
  INSERT INTO eliot.organization_ai_motor(organization_id,enabled,updated_by)
  VALUES(p_org,p_enabled,actor);
  v_changed:=true;
 ELSIF v_prev IS DISTINCT FROM p_enabled THEN
  UPDATE eliot.organization_ai_motor
   SET enabled=p_enabled,updated_by=actor,updated_at=clock_timestamp()
   WHERE organization_id=p_org;
  v_changed:=true;
 END IF;
 RETURN jsonb_build_object('organization_id',p_org,'enabled',p_enabled,'changed',v_changed);
END $fn$;

-- Alta de empresa nueva: motor IA encendido por defecto (si la plataforma ya tiene OpenAI).
CREATE OR REPLACE FUNCTION eliot.owner_provision_company(p_holding uuid,p_name text,p_project_name text,p_project_summary text,
 p_repository text,p_website text,p_capabilities text[],p_key uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,eliot AS $fn$
DECLARE actor uuid; h eliot.holdings; saved eliot.holding_companies; v_org uuid; v_slot integer; cap text; n integer;
 caps text[]; result jsonb;
BEGIN
 actor:=eliot.holding_actor(p_holding);
 IF actor IS NULL THEN RAISE EXCEPTION 'Not authorized' USING ERRCODE='42501'; END IF;
 IF current_user<>'eliot_migrator' THEN RAISE EXCEPTION 'Holding function ownership must be corrected' USING ERRCODE='55000'; END IF;
 caps:=COALESCE(p_capabilities,ARRAY[]::text[]);
 IF p_key IS NULL OR p_name IS NULL OR length(trim(p_name)) NOT BETWEEN 2 AND 120
 OR p_project_name IS NULL OR length(trim(p_project_name)) NOT BETWEEN 2 AND 120
 OR p_project_summary IS NULL OR length(trim(p_project_summary)) NOT BETWEEN 10 AND 600
 OR NOT eliot.valid_company_links(p_repository,p_website)
 OR array_ndims(caps)>1 OR cardinality(caps)>8 OR array_position(caps,NULL) IS NOT NULL
 OR (SELECT count(DISTINCT x) FROM unnest(caps) x)<>cardinality(caps)
 OR EXISTS(SELECT 1 FROM unnest(caps) x WHERE x NOT IN ('repository','website','seo','marketing','email','orders','monitoring','automation')) THEN
  RAISE EXCEPTION 'Invalid company request' USING ERRCODE='22023'; END IF;
 SELECT * INTO h FROM eliot.holdings WHERE id=p_holding FOR UPDATE;
 SELECT * INTO saved FROM eliot.holding_companies WHERE holding_id=p_holding AND request_key=p_key;
 IF FOUND THEN
  IF saved.created_by IS DISTINCT FROM actor OR (SELECT name FROM eliot.organizations WHERE id=saved.organization_id) IS DISTINCT FROM trim(p_name) THEN
   RAISE EXCEPTION 'Conflicting company retry' USING ERRCODE='22023'; END IF;
  v_org:=saved.organization_id; v_slot:=saved.slot;
 ELSE
  IF EXISTS(SELECT 1 FROM eliot.holding_companies c JOIN eliot.organizations o ON o.id=c.organization_id
     WHERE c.holding_id=p_holding AND lower(o.name)=lower(trim(p_name))) THEN
   RAISE EXCEPTION 'Company name already used in this holding' USING ERRCODE='55000'; END IF;
  SELECT min(s) INTO v_slot FROM generate_series(1,h.max_companies) s
   WHERE NOT EXISTS(SELECT 1 FROM eliot.holding_companies c WHERE c.holding_id=p_holding AND c.slot=s);
  IF v_slot IS NULL THEN RAISE EXCEPTION 'Holding company limit reached' USING ERRCODE='55000'; END IF;
  INSERT INTO eliot.organizations(name) VALUES(trim(p_name)) RETURNING id INTO v_org;
  INSERT INTO eliot.organization_memberships(organization_id,user_id,role,status) VALUES(v_org,actor,'owner','active');
  INSERT INTO eliot.holding_companies(holding_id,organization_id,slot,created_by,request_key) VALUES(p_holding,v_org,v_slot,actor,p_key);
  INSERT INTO eliot.organization_profiles(organization_id,project_name,project_summary,repository,website_url,updated_by)
  VALUES(v_org,trim(p_project_name),trim(p_project_summary),NULLIF(trim(p_repository),''),NULLIF(trim(p_website),''),actor);
  PERFORM eliot.ensure_capability_departments(v_org,NULL);
  FOREACH cap IN ARRAY caps LOOP
   INSERT INTO eliot.organization_capabilities(organization_id,capability) VALUES(v_org,cap);
   PERFORM eliot.ensure_capability_departments(v_org,cap);
  END LOOP;
  INSERT INTO eliot.organization_ai_motor(organization_id,enabled,updated_by) VALUES(v_org,true,actor);
  INSERT INTO eliot.holding_audit(holding_id,organization_id,actor,action,detail)
  VALUES(p_holding,v_org,actor,'company_provisioned',jsonb_build_object('slot',v_slot,'capabilities',to_jsonb(caps),'request_key',p_key));
 END IF;
 SELECT count(*) INTO n FROM eliot.ai_workers WHERE organization_id=v_org;
 SELECT jsonb_build_object('holding_id',p_holding,'organization_id',v_org,'slot',v_slot,'replayed',saved.organization_id IS NOT NULL,
  'departments',(SELECT jsonb_agg(jsonb_build_object('id',d.id,'name',d.name) ORDER BY t.sort)
    FROM eliot.departments d JOIN eliot.company_department_template() t ON t.department=d.name WHERE d.organization_id=v_org),
  'workers_created',n,'provider_called',false) INTO result;
 RETURN result;
END $fn$;

-- Netplayer + Digitalhosting: motor encendido (idempotente).
INSERT INTO eliot.organization_ai_motor(organization_id,enabled,updated_by)
SELECT o.id,true,m.user_id
FROM eliot.organizations o
JOIN eliot.organization_memberships m ON m.organization_id=o.id AND m.role='owner' AND m.status='active'
WHERE o.id IN (
 '26e4a94d-c1fb-4beb-870e-6da6c2fe9ad1'::uuid,
 'f6fd627c-688c-47af-9713-0ebaa5421ead'::uuid
)
ON CONFLICT (organization_id) DO UPDATE
 SET enabled=true,updated_at=clock_timestamp(),updated_by=EXCLUDED.updated_by;

REVOKE ALL ON FUNCTION eliot.organization_ai_motor_enabled(uuid),
 eliot.my_organization_ai_motor(uuid),eliot.owner_set_organization_ai_motor(uuid,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION eliot.my_organization_ai_motor(uuid),eliot.owner_set_organization_ai_motor(uuid,boolean) TO eliot_identity;
GRANT EXECUTE ON FUNCTION eliot.organization_ai_motor_enabled(uuid) TO eliot_execution_worker,eliot_identity;
COMMIT;
