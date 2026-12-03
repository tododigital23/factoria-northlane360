"""PG desechable (044): motor IA por empresa. Solo el propietario lo cambia; provision lo enciende."""
from pathlib import Path
exec(Path('tests/pg/document_plans.py').read_text().split('\nt=new_task();')[0])

def ident(sql, args=(), subject='test|ownerA'):
    return query(sql, args, role='eliot_identity', subject=subject)

def setm(org, on, subject='test|ownerA'):
    return ident('SELECT eliot.owner_set_organization_ai_motor(%s,%s)', (org, on), subject)[0][0]

def mine(org, subject='test|ownerA'):
    return ident('SELECT eliot.my_organization_ai_motor(%s)', (org,), subject)[0][0]

def enabled(org, role='eliot_execution_worker'):
    return query('SELECT eliot.organization_ai_motor_enabled(%s)', (org,), role=role)[0][0]

# 1. Sin fila = apagado; el trabajador puede consultarlo.
assert enabled(ORG) is False
assert mine(ORG) == {'organization_id': str(ORG), 'enabled': False, 'updated_at': None}
# 2. Solo el propietario de ESA empresa.
denied(lambda: setm(ORG, True, 'nadie|x'), psycopg.errors.InsufficientPrivilege)
denied(lambda: mine(ORG, 'nadie|x'), psycopg.errors.InsufficientPrivilege)
denied(lambda: setm(OTHER, True), psycopg.errors.InsufficientPrivilege)
denied(lambda: setm(ORG, True, 'test|memberA'), psycopg.errors.InsufficientPrivilege)
assert mine(ORG, 'test|memberA')['enabled'] is False
denied(lambda: setm(ORG, None), psycopg.errors.InvalidParameterValue)
denied(lambda: query('SELECT eliot.owner_set_organization_ai_motor(%s,true)', (ORG,), role='eliot_execution_worker'),
       psycopg.errors.InsufficientPrivilege)
# 3. Encender / apagar; idempotente.
r = setm(ORG, True)
assert r['enabled'] is True and r['changed'] is True and enabled(ORG) is True
assert setm(ORG, True)['changed'] is False and mine(ORG)['enabled'] is True and mine(ORG)['updated_at']
assert enabled(OTHER) is False
r = setm(ORG, False)
assert r == {'organization_id': str(ORG), 'enabled': False, 'changed': True} and enabled(ORG) is False
assert setm(ORG, False)['changed'] is False
# 4. Provision de empresa nueva deja el motor encendido.
owner_a = query("SELECT id FROM eliot.users WHERE external_subject='test|ownerA'")[0][0]
H = query("INSERT INTO eliot.holdings(name) VALUES('Holding motor IA CI') RETURNING id")[0][0]
query('INSERT INTO eliot.holding_owners(holding_id,user_id) VALUES(%s,%s)', (H, owner_a))
key = uuid4()
c = query('SELECT eliot.owner_provision_company(%s,%s,%s,%s,%s,%s,%s,%s)',
          (H, 'Empresa Motor', 'Proyecto Motor', 'Proyecto de prueba del motor IA auto',
           'tu-organizacion/motor', 'https://motor.example.com', [], key),
          role='eliot_identity', subject='test|ownerA')[0][0]
assert c['replayed'] is False and enabled(c['organization_id']) is True
assert mine(c['organization_id'])['enabled'] is True
# 5. Sin acceso directo a la tabla.
for role in ('eliot_identity', 'eliot_execution_worker'):
    denied(lambda: query('SELECT * FROM eliot.organization_ai_motor', role=role), psycopg.errors.InsufficientPrivilege)
print('PG motor IA 044: propietario, provision auto-on y aislamiento superados')
