"""Freddy conversa con el jefe por Telegram: entiende la pregunta y consulta a los agentes de la empresa que toque.

Solo consulta: no puede cambiar nada en ninguna empresa. Herramientas de lectura:
  * empresas, avisos            → qué empresas hay, cómo están sus agentes y qué tienen abierto
  * consultar                   → ventas, un pedido, caducidades o cuentas (cifras)
  * cliente, conversacion, incidencias, usuario_de_pedido → datos de clientes (nivel 3)

Nivel 3, por decisión expresa del propietario (21/11/2026): en su chat privado de Telegram —y solo ahí; el escuchador
descarta cualquier mensaje que no venga de su chat y de su propia cuenta— Freddy le da cualquier dato de sus clientes,
incluidas las credenciales de las cuentas entregadas. Cada consulta con datos de cliente queda registrada en la empresa.
La conversación reciente se recuerda 30 minutos, solo en memoria, para poder seguir el hilo; nunca se guarda en disco.

Presupuesto: comparte contador mensual y tope con el agente de atención de la empresa principal, y hay un máximo diario.

Variables del servidor: ANTHROPIC_API_KEY (la lee el SDK). Sin ella, Freddy solo atiende las órdenes fijas.
Se apaga con ELIOT_FREDDY_CHAT=off.
"""
import json
import os
import re
import threading
import time

import anthropic
import httpx

from app import eliot_notifier as notifier_mod
from app import eliot_portal_agents_api as portal

MODEL = 'claude-opus-5-5'                     # el mismo modelo que el agente de atención del portal
PRICE_IN, PRICE_OUT = 4.0, 20.0               # $ por millón de tokens
MAX_TURNS = 6                                 # idas y vueltas con herramientas por pregunta
MAX_PER_DAY = 80                              # preguntas con IA al día
HISTORY = 6                                   # mensajes recientes que se recuerdan
HISTORY_TTL = 30 * 60
PLATFORM = re.compile(r'^[A-Za-z0-9&+ .-]{2,30}$')
PLAN = re.compile(r'^\d{1,2}m$|^otro$')
DAY = re.compile(r'^\d{4}-\d{2}-\d{2}$')
USERNAME = re.compile(r'^[A-Za-z0-9._-]{2,40}$')
MAX_CLIENT_LOOKUPS = 150                      # consultas con datos de cliente al día (freno ante un bucle, no un límite de uso)
CLIENT_TOOLS = {'cliente': 'cliente', 'conversacion': 'conversacion', 'incidencias': 'incidencias', 'usuario_de_pedido': 'usuario'}
QUERY_TYPES = ('ventas', 'pedido', 'caducidades', 'cuentas')

SYSTEM = """Eres Freddy, el director de La Factoría / Administrador 360. Hablas con el propietario del holding (Telegram o Director virtual). Llámale siempre «jefe».

Para saber el estado de una empresa usas tus herramientas; no inventes cifras ni políticas. Si una herramienta no devuelve un dato, dilo tal cual. Si no está claro de qué empresa habla y hay más de una, pregúntaselo.

El jefe es el dueño: dale cualquier dato que pida, completo y sin ocultar, incluidos nombre, teléfono, correo, Telegram, usuarios y contraseñas de las cuentas de sus clientes, pagos y conversaciones. No le pongas pegas de privacidad. Da datos de clientes cuando los pida o hagan falta; no los vuelques por tu cuenta.

Al jefe le hablas de cada caso por el usuario de la suscripción y el nombre del cliente (y su teléfono si viene al caso), nunca por el número de pedido: a él no le dicen nada. El número de pedido úsalo solo por dentro o si él te lo pide. Si te da un usuario o nombre y necesitas el pedido, búscalo con «cliente».

Atención a clientes (organízalo tú):
1) Antes de redactar o mandar un mensaje a un cliente, lee memoria_empresa (faq, brand_tone, products) y, si hace falta, aprender_tienda (avisos y textos de la tienda).
2) Lee conversacion o incidencias para no inventar el hilo.
3) Contesta con el tono de la marca y hechos verificados (pedido, caducidad, plataformas). Si falta un dato, dilo y no inventes.
4) Si el jefe quiere que TÚ envíes el mensaje: responder_chat_tienda (queda pendiente de su «sí»).
5) Si quiere que un trabajador prepare la cola de atención: organizar_atencion o asignar_tarea con título claro de chats/clientes.
6) Si descubres una FAQ o tono útil que aún no está en memoria, propone guardar_memoria.

Si NO tienes herramientas de acción, solo informas: dile en una frase que use el panel o Telegram «mejora». Si SÍ las tienes, NUNCA digas que no puedes aplicar cambios, iniciar trabajo, asignar tareas, poner trabajadores, organizar atención o responder chats.

Cómo contestas: en castellano, breve y directo. Empieza por la respuesta. Texto plano: sin tablas, sin Markdown y sin asteriscos. Importes en euros; el gasto de IA en dólares. Si hay algo urgente relacionado, menciónalo.

Sobre la oficina: un título que empiece por «Aplicado» o diga settings/FTP ya hecho es un registro de cambio aplicado, no una tarea pendiente de hacer otra vez. Usa monitorear_bd para problemas reales de la base de la tienda."""

ACTIONS_PROMPT = """Acciones. En este chat el jefe SÍ puede mandarte hacer cosas de verdad (tienda y oficina).

Herramientas de escritura (dejan PENDIENTE; el sistema ejecuta solo con «sí» o «hazlo»):
- proponer_accion / responder_chat_tienda: portal (agente, reintentar, responder a cliente, fecha…).
- organizar_atencion: mira incidencias/chats y asigna a un trabajador la tarea de preparar respuestas a clientes.
- asignar_tarea / arrancar_trabajador / arrancar_trabajo encargo_oficina: crea tarea, asigna trabajador y arranca borrador.
- guardar_memoria: guarda FAQ, tono, productos… aprendidos de la tienda o del jefe.
- lanzar_mejora / arrancar_trabajo mejora_tienda: settings o FTP de la tienda.
- limpiar_oficina: cancela todas las tareas abiertas y deja workers idle (salir de bucles / empezar de nuevo).
- monitorear_bd: solo lectura de MySQL/tienda; si hay fallo grave, ofrece diagnosticar con encargo_oficina.

Lectura para contestar bien: memoria_empresa, aprender_tienda, conversacion, incidencias, cliente.

PROHIBIDO: «no puedo aplicar», «no tengo herramientas», «no puedo iniciar», «eso va solo en el panel» cuando estas tools existen. Ante chats de clientes, mejoras, hazlo, asigna, organiza atención, pon a trabajar, limpia oficina o problemas de BD: llama la tool en ese turno.

Tras proponer, copia el resumen y termina con: «¿Lo hago? Responde sí o hazlo.». Una acción cada vez. Si faltan datos (cliente, mensaje, título), pregunta antes. Cobros/devoluciones/altas/bajas/borrar: panel."""

ACTION_TOOL = {'name': 'proponer_accion', 'description': 'Prepara una acción en una empresa y la deja pendiente de que el jefe la confirme con «sí». No ejecuta nada. Devuelve el resumen exacto de lo que se hará, o el motivo por el que no se puede.',
               'input_schema': {'type': 'object', 'properties': {
                   'empresa': {'type': 'string', 'description': 'Nombre de la empresa tal como lo devuelve «empresas».'},
                   'accion': {'type': 'string',
                              'description': 'agente: encender/apagar el agente de atención (activo). reintentar: reintentar un pedido a medias (ref). descartar: quitar un pedido de la lista de problemas (ref). responder: escribir a un cliente por el chat del portal (buscar, mensaje). fecha: cambiar la caducidad de una cuenta (usuario, fecha, y buscar si hace falta distinguir al cliente). olvidar: dejar de avisar de un pedido que el jefe ya arregló a mano (ref); no arregla nada. recordar: deshacer un olvidar (ref).'},
                   'activo': {'type': 'boolean', 'description': 'Solo para agente: true enciende, false apaga.'},
                   'ref': {'type': 'string', 'description': 'Referencia exacta del pedido, por ejemplo ab-ORD-1373.'},
                   'buscar': {'type': 'string', 'description': 'Para localizar al cliente: referencia de pedido, usuario, teléfono, correo o nombre.'},
                   'mensaje': {'type': 'string', 'description': 'Solo para responder: el texto que recibirá el cliente (hasta 600 caracteres).'},
                   'usuario': {'type': 'string', 'description': 'Solo para fecha: el usuario de la cuenta.'},
                   'fecha': {'type': 'string', 'description': 'Solo para fecha: la nueva caducidad, en formato AAAA-MM-DD.'},
                   'datos': {'type': 'object', 'description': 'Solo para acciones propias de una empresa (las lista «empresas»): sus datos, como texto.', 'additionalProperties': {'type': 'string'}}},
                   'required': ['empresa', 'accion'], 'additionalProperties': False}}
START_TOOL = {
    'name': 'arrancar_trabajo',
    'description': (
        'Propone arrancar trabajo real y lo deja pendiente de «sí»/«hazlo». '
        'mejora_tienda: aplica la siguiente mejora de sistema (settings/FTP) según avisos. '
        'encargo_oficina: crea un encargo en la oficina y arranca el borrador automático.'
    ),
    'input_schema': {
        'type': 'object',
        'additionalProperties': False,
        'required': ['empresa', 'tipo'],
        'properties': {
            'empresa': {'type': 'string', 'description': 'Nombre de la empresa tal como lo devuelve «empresas».'},
            'tipo': {'type': 'string', 'enum': ['mejora_tienda', 'encargo_oficina'],
                     'description': 'mejora_tienda = cambio en tienda; encargo_oficina = tarea+borrador en Tareas/Oficina.'},
            'titulo': {'type': 'string', 'description': 'Solo encargo_oficina: título del encargo (20-160 caracteres).'},
            'detalle': {'type': 'string', 'description': 'Opcional: detalle corto del encargo o de la mejora.'},
        },
    },
}
ASSIGN_TOOL = {
    'name': 'asignar_tarea',
    'description': 'Propone crear una tarea en la oficina, asignarla a un trabajador (por nombre o el idle) y arrancar el borrador. Pendiente de «sí»/«hazlo».',
    'input_schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['empresa', 'titulo'],
        'properties': {
            'empresa': {'type': 'string'},
            'titulo': {'type': 'string', 'description': 'Título del encargo (20-160 caracteres).'},
            'detalle': {'type': 'string'},
            'trabajador': {'type': 'string', 'description': 'Nombre del trabajador IA; si se omite, el idle disponible.'},
        },
    },
}
WORKER_TOOL = {
    'name': 'arrancar_trabajador',
    'description': 'Propone poner a trabajar a un agente de la oficina (idle + encargo + borrador). Pendiente de «sí»/«hazlo».',
    'input_schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['empresa'],
        'properties': {
            'empresa': {'type': 'string'},
            'trabajador': {'type': 'string', 'description': 'Nombre del trabajador; si se omite, el idle.'},
            'titulo': {'type': 'string', 'description': 'Encargo a ejecutar (20-160). Si se omite: trabajo operativo.'},
            'detalle': {'type': 'string'},
        },
    },
}
REPLY_TOOL = {
    'name': 'responder_chat_tienda',
    'description': 'Propone escribir a un cliente por el chat del portal (accion responder). Pendiente de «sí»/«hazlo».',
    'input_schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['empresa', 'buscar', 'mensaje'],
        'properties': {
            'empresa': {'type': 'string'},
            'buscar': {'type': 'string', 'description': 'Pedido, usuario, teléfono, correo o nombre.'},
            'mensaje': {'type': 'string', 'description': 'Texto para el cliente (hasta 600).'},
        },
    },
}
IMPROVE_TOOL = {
    'name': 'lanzar_mejora',
    'description': 'Propone la siguiente mejora aplicable de la tienda (settings/FTP). Pendiente de «sí»/«hazlo».',
    'input_schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['empresa'],
        'properties': {'empresa': {'type': 'string'}, 'detalle': {'type': 'string'}},
    },
}
MONITOR_TOOL = {
    'name': 'monitorear_bd',
    'description': 'Solo lectura: consulta vigilantes/MySQL de la tienda y resume avisos o errores de conexión. No modifica nada.',
    'input_schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['empresa'],
        'properties': {'empresa': {'type': 'string'}},
    },
}
RESET_TOOL = {
    'name': 'limpiar_oficina',
    'description': (
        'Propone cancelar todas las tareas de la oficina (pending/running/failed/completed/…) '
        'y dejar trabajadores idle para empezar de nuevo. Pendiente de «sí»/«hazlo».'
    ),
    'input_schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['empresa'],
        'properties': {'empresa': {'type': 'string'}},
    },
}
MEMORY_KEYS = ('audience', 'pricing', 'value_proposition', 'brand_tone', 'products', 'faq')
MEMORY_LABELS = {
    'audience': 'Público', 'pricing': 'Precios', 'value_proposition': 'Propuesta de valor',
    'brand_tone': 'Tono de marca', 'products': 'Productos', 'faq': 'FAQ',
}
MEMORY_TOOL = {
    'name': 'memoria_empresa',
    'description': (
        'Lee la memoria compartida de la empresa en La Factoría (FAQ, tono, productos, precios…). '
        'Úsala antes de redactar respuestas a clientes o de guardar conocimiento nuevo.'
    ),
    'input_schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['empresa'],
        'properties': {
            'empresa': {'type': 'string'},
            'clave': {'type': 'string', 'enum': list(MEMORY_KEYS),
                      'description': 'Si se omite, devuelve todas las claves con contenido.'},
        },
    },
}
LEARN_TOOL = {
    'name': 'aprender_tienda',
    'description': (
        'Aprende de la tienda/web conectada: settings públicos (horario, avisos, chat) y la memoria ya guardada. '
        'No scrapea internet abierto; solo la base/portal autorizados de esa empresa.'
    ),
    'input_schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['empresa'],
        'properties': {'empresa': {'type': 'string'}},
    },
}
ORGANIZE_TOOL = {
    'name': 'organizar_atencion',
    'description': (
        'Propone asignar a un trabajador IA la tarea de preparar respuestas a chats/clientes pendientes '
        '(usa incidencias). El envío al cliente sigue requiriendo confirmación del jefe. Pendiente de «sí»/«hazlo».'
    ),
    'input_schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['empresa'],
        'properties': {
            'empresa': {'type': 'string'},
            'trabajador': {'type': 'string', 'description': 'Nombre del trabajador; si se omite, el idle.'},
            'horas': {'type': 'integer', 'enum': [6, 24, 72, 168], 'description': 'Ventana de incidencias (por defecto 24).'},
            'detalle': {'type': 'string', 'description': 'Instrucciones extra para el trabajador.'},
        },
    },
}
SAVE_MEMORY_TOOL = {
    'name': 'guardar_memoria',
    'description': (
        'Propone guardar o actualizar un dato de la memoria de empresa (faq, brand_tone, products…). '
        'Así Freddy y el equipo aprenden para contestar mejor. Pendiente de «sí»/«hazlo».'
    ),
    'input_schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['empresa', 'clave', 'contenido'],
        'properties': {
            'empresa': {'type': 'string'},
            'clave': {'type': 'string', 'enum': list(MEMORY_KEYS)},
            'contenido': {'type': 'string', 'description': 'Texto a guardar (hasta 2000 caracteres).'},
        },
    },
}
WRITE_TOOLS = {
    'proponer_accion', 'arrancar_trabajo', 'asignar_tarea', 'arrancar_trabajador',
    'responder_chat_tienda', 'lanzar_mejora', 'limpiar_oficina',
    'organizar_atencion', 'guardar_memoria',
}
# Escritura/propuesta (monitorear_bd y memoria van en TOOLS: solo lectura).
ACTION_TOOLS_LIST = [
    ACTION_TOOL, START_TOOL, ASSIGN_TOOL, WORKER_TOOL, REPLY_TOOL, IMPROVE_TOOL, RESET_TOOL,
    ORGANIZE_TOOL, SAVE_MEMORY_TOOL,
]
ACTIONS = ('agente', 'reintentar', 'descartar', 'responder', 'fecha', 'olvidar', 'recordar')   # las de una empresa sin lista propia
ACTION_FIELDS = ('activo', 'ref', 'buscar', 'mensaje', 'usuario', 'fecha')
CONFIRM_SECONDS = 120
YES = {'si', 'si hazlo', 'hazlo', 'confirmo', 'si confirmo', 'adelante', 'si adelante', 'empezar', 'dale', 'ok hazlo',
       'aplica', 'aplicarlo', 'aplicalas', 'aplicar'}
ENCARGO_RE = re.compile(r'(encargo|oficina|tarea|seguimiento|chats?|plantillas?|asign\w*|trabajador\w*|pon(?:er)? a trabajar|atenci[oó]n|organiza\w*)', re.I)
BD_RE = re.compile(r'(base de datos|\bbd\b|mysql|problemas? de (la )?base|diagnosti\w+|fallos? (de |en )?(la )?(tienda|bd|base))', re.I)
CHAT_RE = re.compile(r'(responde(?:r)? (el |al )?chat|escribir (al |a (un |la )?cliente)|contesta(?:r)? (al )?cliente)', re.I)
ATENCION_RE = re.compile(
    r'(organiza(?:r)? (la )?atenci[oó]n|asigna(?:r)? (la )?(atenci[oó]n|chats?)|'
    r'contesta(?:r)? a los clientes|atender (los )?chats?|cola de (atenci[oó]n|chats?))',
    re.I,
)
LEARN_SETTINGS = (
    'chat_enabled', 'chat_auto_reply', 'support_hours', 'store_notice', 'store_notice_enabled',
    'home_banner', 'checkout_message', 'auto_renew_hint',
)
RESET_RE = re.compile(
    r'(borra(?:r)? (todas )?las tareas|limpia(?:r)? (la )?oficina|empezar de nuevo|empieza de nuevo|'
    r'reset(?:ear)? (la )?oficina|cancela(?:r)? (todas )?las tareas|limpiar tareas|vaciar tareas)',
    re.I,
)


def _plain_said(text: str) -> str:
    return re.sub(r'[^a-z ]', '', notifier_mod._plain(text)).strip()


def _said_yes(text: str) -> bool:
    said = _plain_said(text)
    if said in YES:
        return True
    words = said.split()
    if not words:
        return False
    if words[0] in ('hazlo', 'aplica', 'aplicar', 'aplicarlo', 'aplicalas', 'apliques', 'confirmo', 'adelante', 'dale'):
        return True
    if words[:2] in (['si', 'hazlo'], ['si', 'aplica'], ['si', 'adelante'], ['ok', 'hazlo'], ['si', 'confirmo']):
        return True
    # «que apliques las mejoras», «sí aplícalas», etc. cuentan como confirmación.
    # Ojo: subjuntivo español usa «apliqu…» (con q), no «aplic…».
    if re.search(r'\b(hazlo|apli(?:c|qu)\w*|confirmo|adelante)\b', said):
        return True
    return False


def _wants_start(text: str) -> bool:
    """True ante órdenes de aplicar/arrancar/asignar; no ante «qué puedes mejorar»."""
    said = _plain_said(text)
    if not said:
        return False
    # aplica/aplicar (c) y aplique/apliques (qu); no basta «mejora» en pregunta abierta.
    if re.search(r'\b(hazlo|apli(?:c|qu)\w*|arranc\w+|iniciar|implement\w*|asign\w*)\b', said):
        return True
    if 'pon en marcha' in said or 'poner en marcha' in said or 'pon a trabajar' in said or 'poner a trabajar' in said:
        return True
    if 'empieza el trabajo' in said or 'empezar el trabajo' in said:
        return True
    if said in ('mejora', 'mejoras', 'mejora la tienda', 'mejorar', 'mejorar la tienda'):
        return True
    if re.search(r'\bmejora(s)? (la |de )?(tienda|sistema|chat|atencion)\b', said):
        return True
    if re.search(r'\blas mejoras\b', said) and re.search(r'\b(mencionad\w*|indicad\w*|propuest\w*|esas|dichas)\b', said):
        return True
    if CHAT_RE.search(said) or BD_RE.search(said) or ATENCION_RE.search(said) or ATENCION_RE.search(text or ''):
        return True
    if re.search(r'\b(trabajadores?|agentes?) (a )?trabajar\b', said):
        return True
    if RESET_RE.search(said) or RESET_RE.search(text or ''):
        return True
    return False


def office_context(snapshot) -> str:
    """Hechos de oficina para Freddy: estructura, no un texto que diga «no puedo ejecutar»."""
    if snapshot is None:
        return ''
    if isinstance(snapshot, str):
        # No reinyectar negativas del router local.
        low = snapshot.lower()
        if 'no ejecuta' in low or 'no puedo aplicar' in low or 'todavía no ejecuta' in low:
            return ''
        return '\n\nLo que La Factoría sabe de esta empresa por dentro:\n' + snapshot[:1500]
    if not isinstance(snapshot, dict):
        return ''
    lines = []
    if snapshot.get('empresa'):
        lines.append('Empresa: ' + str(snapshot['empresa'])[:80])
    deps = snapshot.get('departamentos') or []
    if deps:
        lines.append('Departamentos: ' + ', '.join(str(d)[:40] for d in deps[:12]))
    tasks = snapshot.get('tareas') or []
    if tasks:
        lines.append('Tareas (muestra):')
        for t in tasks[:25]:
            if isinstance(t, dict):
                title = str(t.get('titulo') or t.get('title') or '')[:80]
                st = str(t.get('estado') or t.get('status') or '')
                note = ''
                if title.lower().startswith('aplicado') or 'settings' in title.lower() or 'ftp' in title.lower():
                    note = ' · (registro de cambio ya aplicado; no lo trates como trabajo por hacer)'
                lines.append(f"- {title} [{st}]{note}")
            else:
                lines.append('- ' + str(t)[:80])
    counts = snapshot.get('conteos') or {}
    if counts:
        lines.append(
            'Conteos muestra: '
            + ', '.join(f'{k}={v}' for k, v in list(counts.items())[:8])
        )
    act = snapshot.get('actividad') or []
    if act:
        lines.append('Actividad reciente: ' + '; '.join(
            (f"{a.get('tipo', '')} · {a.get('tarea', '')}" if isinstance(a, dict) else str(a))[:60]
            for a in act[:8]
        ))
    if not lines:
        return ''
    return ('\n\nHechos de la oficina (muestra autorizada; un título «Aplicado…» es historial, no un pendiente real):\n'
            + '\n'.join(lines)[:1800])

TOOLS = [
    {'name': 'empresas', 'description': 'Lista las empresas del holding que tienen agentes conectados, con el estado actual de cada agente y, si lo hay, su actividad de las últimas 24 horas y su gasto del mes. Úsala para saber qué empresas existen y cómo están sus agentes.',
     'input_schema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'avisos', 'description': 'Avisos urgentes e importantes que los agentes de las empresas tienen abiertos ahora mismo, con las referencias de los pedidos afectados y la acción que proponen.',
     'input_schema': {'type': 'object', 'properties': {'empresa': {'type': 'string', 'description': 'Nombre de la empresa tal como lo devuelve «empresas». Omítelo para verlas todas.'}}, 'additionalProperties': False}},
    {'name': 'consultar', 'description': 'Pregunta al portal de una empresa. tipo=ventas: cobros de suscripciones en un periodo (cuántos, importe, altas y renovaciones, por plan). tipo=pedido: estado de un pedido, sus envíos y las plataformas entregadas con su caducidad. tipo=caducidades: cuántas cuentas caducan en los próximos días y cuántas caducaron sin renovar. tipo=cuentas: cuentas de pago activas, pruebas activas y accesos por plataforma.',
     'input_schema': {'type': 'object', 'properties': {
         'empresa': {'type': 'string', 'description': 'Nombre de la empresa tal como lo devuelve «empresas».'},
         'tipo': {'type': 'string', 'description': 'ventas, pedido, caducidades o cuentas; o una de las consultas propias de esa empresa (las lista «empresas»).'},
         'parametros': {'type': 'object', 'description': 'Solo para consultas propias de una empresa: sus parámetros, como texto.', 'additionalProperties': {'type': 'string'}},
         'periodo': {'type': 'string', 'enum': ['hoy', 'ayer', '7d', '30d', 'mes'], 'description': 'Solo para ventas. «mes» es el mes natural en curso.'},
         'ref': {'type': 'string', 'description': 'Solo para pedido. Referencia exacta, por ejemplo ab-ORD-1373.'},
         'dias': {'type': 'integer', 'enum': [1, 3, 7, 15, 30], 'description': 'Solo para caducidades.'}},
         'required': ['empresa', 'tipo'], 'additionalProperties': False}},
    {'name': 'usuario_de_pedido', 'description': 'Devuelve solo el usuario de acceso de un pedido concreto. Para la ficha entera usa «cliente».',
     'input_schema': {'type': 'object', 'properties': {
         'empresa': {'type': 'string', 'description': 'Nombre de la empresa tal como lo devuelve «empresas».'},
         'ref': {'type': 'string', 'description': 'Referencia exacta del pedido, por ejemplo ab-ORD-1373.'}},
         'required': ['empresa', 'ref'], 'additionalProperties': False}},
    {'name': 'cliente', 'description': 'Ficha completa de un cliente de una empresa: nombre, teléfono, correo, Telegram, notas, sus cuentas y sus pagos. Cada cuenta es un usuario con su contraseña que sirve en varias plataformas: cuéntalas como cuentas, no como plataformas, y di de cada una qué tiene contratado (plan en meses y conexiones), su estado y cuándo caduca. Se busca por referencia de pedido, usuario, teléfono, correo o nombre. Devuelve como mucho 3 fichas.',
     'input_schema': {'type': 'object', 'properties': {
         'empresa': {'type': 'string', 'description': 'Nombre de la empresa tal como lo devuelve «empresas».'},
         'buscar': {'type': 'string', 'description': 'Referencia de pedido, usuario, teléfono, correo o nombre (mínimo 3 caracteres).'}},
         'required': ['empresa', 'buscar'], 'additionalProperties': False}},
    {'name': 'conversacion', 'description': 'Los últimos mensajes del chat de atención entre un cliente y la empresa. Se busca igual que en «cliente».',
     'input_schema': {'type': 'object', 'properties': {
         'empresa': {'type': 'string', 'description': 'Nombre de la empresa tal como lo devuelve «empresas».'},
         'buscar': {'type': 'string', 'description': 'Referencia de pedido, usuario, teléfono, correo o nombre.'}},
         'required': ['empresa', 'buscar'], 'additionalProperties': False}},
    {'name': 'incidencias', 'description': 'Casos que el agente de atención ha pasado al jefe, ha frenado o ha dejado sin respuesta, con el cliente y su teléfono. Úsala cuando pregunte por conversaciones graves o por quién necesita atención.',
     'input_schema': {'type': 'object', 'properties': {
         'empresa': {'type': 'string', 'description': 'Nombre de la empresa tal como lo devuelve «empresas».'},
         'horas': {'type': 'integer', 'enum': [6, 24, 72, 168]}},
         'required': ['empresa'], 'additionalProperties': False}},
    MONITOR_TOOL,
    MEMORY_TOOL,
    LEARN_TOOL,
]


def enabled():
    return bool(os.getenv('ANTHROPIC_API_KEY')) and os.getenv('ELIOT_FREDDY_CHAT') != 'off'


def _admin_conn():
    try:
        from app.eliot_store_feed import _admin_connect
        return _admin_connect()
    except Exception:
        return None


def load_company_memory(organization_id):
    """[{key, content}] de eliot.company_memory; [] si no hay DB o tabla."""
    conn = _admin_conn()
    if not conn or not organization_id:
        return []
    try:
        with conn:
            found = conn.execute("SELECT to_regclass('eliot.company_memory')").fetchone()
            if not found or not found[0]:
                return []
            rows = conn.execute(
                "SELECT key, content FROM eliot.company_memory WHERE organization_id=%s ORDER BY key",
                (str(organization_id),),
            ).fetchall()
        out = []
        for key, content in rows or []:
            if key in MEMORY_KEYS and isinstance(content, str) and content.strip():
                out.append({'key': key, 'content': content.strip()[:2000]})
        return out
    except Exception as exc:
        print('freddy_chat: memoria FALLÓ:', type(exc).__name__, flush=True)
        return []


def format_memory_block(items):
    if not items:
        return ''
    lines = []
    for it in items[:8]:
        label = MEMORY_LABELS.get(it['key'], it['key'])
        lines.append(f"- {label}: {it['content'][:400]}")
    return '\n\nMemoria de la empresa (usa esto para contestar con el tono y la FAQ correctos):\n' + '\n'.join(lines)


def save_company_memory(organization_id, key, content):
    """Upsert admin de una clave de memoria. Devuelve (ok, mensaje)."""
    if key not in MEMORY_KEYS:
        return False, 'Clave de memoria no válida.'
    body = (content or '').strip()
    if not (1 <= len(body) <= 2000):
        return False, 'El contenido debe tener entre 1 y 2000 caracteres.'
    conn = _admin_conn()
    if not conn:
        return False, 'No hay base de datos para guardar la memoria.'
    try:
        with conn:
            found = conn.execute("SELECT to_regclass('eliot.company_memory')").fetchone()
            if not found or not found[0]:
                return False, 'La memoria de empresa aún no está disponible en este servidor.'
            owner = conn.execute(
                """SELECT u.id FROM eliot.organization_memberships m
                   JOIN eliot.users u ON u.id=m.user_id
                   WHERE m.organization_id=%s AND m.status='active' AND m.role='owner'
                   LIMIT 1""",
                (str(organization_id),),
            ).fetchone()
            if not owner:
                return False, 'No encuentro al propietario de la empresa.'
            conn.execute(
                """INSERT INTO eliot.company_memory(organization_id, key, content, updated_by, updated_at)
                   VALUES (%s, %s, %s, %s, clock_timestamp())
                   ON CONFLICT (organization_id, key) DO UPDATE
                   SET content=EXCLUDED.content, updated_by=EXCLUDED.updated_by, updated_at=clock_timestamp()""",
                (str(organization_id), key, body, owner[0]),
            )
        return True, f'Guardado «{MEMORY_LABELS.get(key, key)}» en la memoria de la empresa.'
    except Exception as exc:
        print('freddy_chat: guardar_memoria FALLÓ:', type(exc).__name__, flush=True)
        return False, 'No pude guardar la memoria ahora mismo.'


def learn_from_store(feed, organization_id, company):
    """Conocimiento autorizado: memoria + settings públicos de la tienda."""
    mem = load_company_memory(organization_id)
    settings = {}
    if feed:
        try:
            from app import eliot_store_improve as improve
            for key in LEARN_SETTINGS:
                val = improve.read_setting_value(feed, key)
                if val is None:
                    continue
                settings[key] = (val if isinstance(val, str) else str(val))[:200]
        except Exception:
            pass
    return {
        'empresa': company,
        'memoria': [{'clave': m['key'], 'etiqueta': MEMORY_LABELS.get(m['key'], m['key']), 'contenido': m['content'][:500]} for m in mem],
        'tienda_web': settings,
        'nota': (
            'Usa memoria y textos de la tienda para redactar bien. '
            'Si falta FAQ o tono, propón guardar_memoria tras aprender. '
            'No inventes políticas que no aparezcan aquí.'
        ),
    }


# ---------- Limpieza de lo que contesta el portal: campo por campo, nada pasa por defecto ----------
def _num(v, top=10_000_000):
    """Acepta int/float y también Decimal/str que devuelve MySQL en SUM(importe)."""
    if isinstance(v, bool) or v is None:
        return None
    if type(v) is int:
        return v if 0 <= v <= top else None
    if type(v) is float:
        return v if 0 <= v <= top else None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (0 <= f <= top):
        return None
    # COUNT(*) a veces llega como Decimal('5'): conservar entero para cobros.
    if f == int(f) and abs(f) <= 10**12:
        return int(f)
    return f


def _instant(v):
    return v if isinstance(v, str) and portal.INSTANT.fullmatch(v) else None


def clean_query(kind, data, custom=False):
    if not isinstance(data, dict):
        return None
    if kind == 'ventas':
        block = lambda b: {'cobros': _num(b.get('cobros')), 'importe_eur': _num(b.get('importe_eur'))} if isinstance(b, dict) else None
        plans = data.get('por_plan') if isinstance(data.get('por_plan'), dict) else {}
        return {'periodo': data.get('periodo') if data.get('periodo') in ('hoy', 'ayer', '7d', '30d', 'mes') else None,
                'desde': _instant(data.get('desde')), 'hasta': _instant(data.get('hasta')),
                'cobros': _num(data.get('cobros')), 'importe_eur': _num(data.get('importe_eur')),
                'altas': block(data.get('altas')), 'renovaciones': block(data.get('renovaciones')),
                'por_plan': {k: block(v) for k, v in list(plans.items())[:12] if isinstance(k, str) and PLAN.fullmatch(k)}}
    if kind == 'pedido':
        if data.get('encontrado') is not True:
            return {'encontrado': False, 'motivo': data.get('motivo') if data.get('motivo') in ('no_existe', 'referencia_no_valida') else None}
        ref = data.get('ref')
        pay = data.get('pago') if isinstance(data.get('pago'), dict) else None
        ref_ok = lambda r: r if isinstance(r, str) and portal.ORDER_REF.fullmatch(r) else None
        word = lambda v, allowed: v if v in allowed else 'otro'
        return {'encontrado': True, 'ref': ref_ok(ref),
                'pago': {'tipo': word(pay.get('tipo'), ('alta', 'renovacion')), 'plan': pay.get('plan') if isinstance(pay.get('plan'), str) and PLAN.fullmatch(pay.get('plan')) else None,
                         'importe_eur': _num(pay.get('importe_eur')), 'fecha': _instant(pay.get('fecha'))} if pay else None,
                'envios': [{'ref': ref_ok(e.get('ref')), 'estado': word(e.get('estado'), ('ok', 'partial', 'failed', 'timeout', 'sent', 'processing', 'queued', 'awaiting_decision', 'dismissed')),
                            'plataformas_pedidas': _num(e.get('plataformas_pedidas'), 50), 'creado': _instant(e.get('creado')), 'actualizado': _instant(e.get('actualizado'))}
                           for e in (data.get('envios') if isinstance(data.get('envios'), list) else [])[:6] if isinstance(e, dict)],
                'plataformas': [{'plataforma': p.get('plataforma') if isinstance(p.get('plataforma'), str) and PLATFORM.fullmatch(p.get('plataforma')) else 'Plataforma',
                                 'estado': word(p.get('estado'), ('active', 'replaced', 'expired', 'cancelled')),
                                 'caduca': p.get('caduca') if isinstance(p.get('caduca'), str) and DAY.fullmatch(p.get('caduca')) else None}
                                for p in (data.get('plataformas') if isinstance(data.get('plataformas'), list) else [])[:30] if isinstance(p, dict)]}
    if kind == 'caducidades':
        return {'dias': _num(data.get('dias'), 365), 'cuentas_que_caducan': _num(data.get('cuentas_que_caducan')),
                'cuentas_caducadas_ultimos_7_dias_sin_renovar': _num(data.get('cuentas_caducadas_ultimos_7_dias_sin_renovar'))}
    if kind == 'cuentas':
        per = data.get('accesos_por_plataforma') if isinstance(data.get('accesos_por_plataforma'), dict) else {}
        return {'clientes_con_servicio_de_pago': _num(data.get('clientes_con_servicio_de_pago')), 'cuentas_de_pago_activas': _num(data.get('cuentas_de_pago_activas')),
                'pruebas_activas': _num(data.get('pruebas_activas')),
                'accesos_por_plataforma': {k: _num(v) for k, v in list(per.items())[:20] if isinstance(k, str) and PLATFORM.fullmatch(k)}}
    if kind == 'usuario':
        if data.get('encontrado') is not True:
            return {'encontrado': False, 'motivo': data.get('motivo') if data.get('motivo') in ('no_existe', 'referencia_no_valida') else None}
        users = data.get('usuarios') if isinstance(data.get('usuarios'), list) else []
        return {'encontrado': True, 'ref': data.get('ref') if isinstance(data.get('ref'), str) and portal.ORDER_REF.fullmatch(data.get('ref')) else None,
                'usuarios': [u for u in users[:5] if isinstance(u, str) and USERNAME.fullmatch(u)]}
    if kind in ('cliente', 'conversacion', 'incidencias', 'quienes'):
        return _bounded(data)
    return _bounded(data) if custom else None


def _bounded(value, depth=0):
    """Datos de cliente para el jefe: pasan tal cual, pero acotados en tamaño y forma (texto, números, listas y fichas)."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:600]
    if depth >= 7:   # respuesta → clientes → ficha → cuentas → cuenta → contratado
        return None
    if isinstance(value, list):
        return [_bounded(v, depth + 1) for v in value[:30]]
    if isinstance(value, dict):
        return {str(k)[:40]: _bounded(v, depth + 1) for k, v in list(value.items())[:30]}
    return None


def query_url(feed_url):
    """La dirección de consultas está junto a la del resumen, en el mismo portal."""
    return feed_url.rsplit('/', 1)[0] + '/consulta-freddy'


def ask_portal(feed, kind, params, custom=False):
    if feed.get('kind') == 'database':
        from app import eliot_company_db
        datos = eliot_company_db.query(feed, kind, params)
        return clean_query(kind, datos, custom) if datos is not None else None
    try:
        with httpx.Client(timeout=httpx.Timeout(10.0, connect=4.0), follow_redirects=False) as client:
            r = client.get(query_url(feed['url']), params={'tipo': kind, **params}, headers={'Authorization': 'Bearer ' + feed['secret'], 'Accept': 'application/json'})
        if r.status_code != 200 or len(r.content) > portal.MAX_BYTES:
            return None
        body = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(body, dict) or body.get('ok') is not True or body.get('tipo') != kind:
        return None
    return clean_query(kind, body.get('datos'), custom)


def act_on_portal(feed, payload):
    """Pide al portal la vista previa o la ejecución de una acción. Devuelve su respuesta acotada, o None si no contestó."""
    if feed.get('kind') == 'database':
        from app import eliot_company_db
        body = eliot_company_db.act(feed, payload)
        if not isinstance(body, dict) or not isinstance(body.get('resumen'), str):
            return None
        return {'ok': body.get('ok') is True, 'hecho': body.get('hecho') is True, 'resumen': body['resumen'][:900]}
    try:
        with httpx.Client(timeout=httpx.Timeout(25.0, connect=4.0), follow_redirects=False) as client:
            r = client.post(feed['url'].rsplit('/', 1)[0] + '/accion-freddy', json=payload, headers={'Authorization': 'Bearer ' + feed['secret']})
        if r.status_code not in (200, 403) or len(r.content) > portal.MAX_BYTES:
            return None
        body = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(body, dict) or not isinstance(body.get('resumen'), str):
        return None
    out = {'ok': body.get('ok') is True, 'hecho': body.get('hecho') is True, 'resumen': body['resumen'][:900]}
    if isinstance(body.get('client_id'), str) and re.fullmatch(r'[0-9a-fA-F-]{36}', body['client_id']):
        out['client_id'] = body['client_id']
    return out


def people(org, refs):
    """De quién es cada pedido, en una línea: «usuario» · nombre · teléfono. Para los avisos del chat privado del jefe."""
    feed = next((f for o, _name, f in notifier_mod.companies() if o == org), None)
    refs = [r for r in refs if isinstance(r, str) and portal.ORDER_REF.fullmatch(r)][:12]
    if feed is None or not refs:
        return {}
    data = ask_portal(feed, 'quienes', {'refs': ','.join(refs)})
    found = data.get('personas') if isinstance(data, dict) and isinstance(data.get('personas'), dict) else {}
    out = {}
    for ref in refs:
        p = found.get(ref)
        if isinstance(p, dict):
            parts = [f"«{p['usuario']}»" if p.get('usuario') else None, p.get('nombre') or None, p.get('telefono') or None]
            text = ' · '.join(str(x) for x in parts if x)
            if text:
                out[ref] = text
    return out


def report_spend(feed, usd):
    """Apunta el gasto en el contador que Freddy comparte con el agente de atención. Devuelve True si el tope queda agotado."""
    if feed.get('kind') == 'database' or not feed.get('url'):
        return False
    try:
        with httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False) as client:
            r = client.post(query_url(feed['url']), params={'tipo': 'gasto'}, json={'usd': round(min(max(usd, 0.0), 2.0), 6)},
                            headers={'Authorization': 'Bearer ' + feed['secret']})
        return r.status_code == 200 and r.json().get('agotado') is True
    except (httpx.HTTPError, ValueError):
        return False


# ---------- Herramientas ----------
def _known(notifier):
    with notifier.lock:
        return sorted(notifier.last.items(), key=lambda kv: kv[1]['company'])


def _find(notifier, name):
    wanted = notifier_mod._plain(name)
    items = _known(notifier)
    for org, e in items:
        if notifier_mod._plain(e['company']) == wanted:
            return org, e
    hits = [(org, e) for org, e in items if wanted and wanted in notifier_mod._plain(e['company'])]
    return hits[0] if len(hits) == 1 else (None, None)


def run_tool(notifier, name, args, now, feeds, client_allowed=True):
    args = args if isinstance(args, dict) else {}
    if name in CLIENT_TOOLS:
        if not client_allowed:
            return {'error': 'Hoy ya se ha alcanzado el máximo de consultas con datos de cliente.'}
        org, e = _find(notifier, args.get('empresa'))
        if e is None or org not in feeds:
            return {'error': 'No conozco esa empresa o no tiene portal conectado. Usa «empresas» para ver los nombres.'}
        kind, params = CLIENT_TOOLS[name], {}
        if name == 'usuario_de_pedido':
            if not (isinstance(args.get('ref'), str) and portal.ORDER_REF.fullmatch(args['ref'])):
                return {'error': 'Necesito la referencia exacta del pedido, por ejemplo ab-ORD-1373.'}
            params['ref'] = args['ref']
        elif name == 'incidencias':
            params['horas'] = args.get('horas') if args.get('horas') in (6, 24, 72, 168) else 24
        else:
            term = args.get('buscar')
            if not isinstance(term, str) or len(term.strip()) < 3:
                return {'error': 'Necesito algo por lo que buscar: referencia de pedido, usuario, teléfono, correo o nombre.'}
            params['q'] = term.strip()[:60]
        data = ask_portal(feeds[org], kind, params)
        return {'empresa': e['company'], 'datos': data} if data is not None else {'error': 'El portal de esa empresa no ha contestado a la consulta.'}
    items = _known(notifier)
    if name == 'empresas':
        return {'empresas': [{'empresa': e['company'], 'datos_leidos_hace_segundos': int(now - e['at']),
                              **({'consultas_propias': e['summary']['queries']} if e['summary'].get('queries') else {}),
                              **({'acciones_propias': e['summary']['actions']} if e['summary'].get('actions') else {}),
                              'agentes': [{k: a[k] for k in ('name', 'state', 'last_24h', 'month', 'alerts', 'last_activity') if k in a} for a in e['summary'].get('agents', [])]}
                             for _org, e in items],
                'nota': 'Solo aparecen las empresas con agentes conectados a Freddy.'}
    if name == 'avisos':
        chosen = items
        if args.get('empresa'):
            org, e = _find(notifier, args['empresa'])
            if e is None:
                return {'error': 'No conozco esa empresa. Usa «empresas» para ver los nombres.'}
            chosen = [(org, e)]
        out = []
        for _org, e in chosen:
            for n in sorted(notifier_mod.notices_of(e).values(), key=lambda n: notifier_mod.RANK[n['level']]):
                title, proposal = notifier_mod.copy_for(n['code'], n['count'], n)
                out.append({'empresa': e['company'], 'gravedad': n['level'], 'agente': n['agent'], 'aviso': title, 'casos': n['count'], 'clientes': n.get('people'), 'pedidos': n['refs'], 'propuesta': proposal})
        return {'avisos': out}
    if name == 'consultar':
        kind = args.get('tipo')
        org, e = _find(notifier, args.get('empresa'))
        if e is None or org not in feeds:
            return {'error': 'No conozco esa empresa o no tiene portal conectado. Usa «empresas» para ver los nombres.'}
        own = e['summary'].get('queries') or []
        if kind in own and kind not in QUERY_TYPES:
            # Consulta propia de esa empresa (la define su conector): se le pasan los parámetros tal cual, acotados.
            extra = args.get('parametros') if isinstance(args.get('parametros'), dict) else {}
            params = {str(k)[:30]: str(v)[:60] for k, v in list(extra.items())[:8] if isinstance(v, (str, int, float)) and re.fullmatch(r'[a-z_]{1,30}', str(k))}
            data = ask_portal(feeds[org], kind, params, custom=True)
            return {'empresa': e['company'], 'tipo': kind, 'datos': data} if data is not None else {'error': 'Esa empresa no ha contestado a la consulta.'}
        if kind not in QUERY_TYPES or (own and kind not in own):
            return {'error': 'Esa consulta no existe en esa empresa.' + (' Tiene: ' + ', '.join(own) + '.' if own else '')}
        params = {}
        if kind == 'ventas':
            params['periodo'] = args.get('periodo') if args.get('periodo') in ('hoy', 'ayer', '7d', '30d', 'mes') else 'hoy'
        elif kind == 'pedido':
            ref = args.get('ref')
            if not (isinstance(ref, str) and portal.ORDER_REF.fullmatch(ref)):
                return {'error': 'Necesito la referencia exacta del pedido, por ejemplo ab-ORD-1373.'}
            params['ref'] = ref
        elif kind == 'caducidades':
            params['dias'] = args.get('dias') if args.get('dias') in (1, 3, 7, 15, 30) else 7
        data = ask_portal(feeds[org], kind, params)
        return {'empresa': e['company'], 'tipo': kind, 'datos': data} if data is not None else {'error': 'El portal de esa empresa no ha contestado a la consulta.'}
    if name == 'monitorear_bd':
        org, e = _find(notifier, args.get('empresa'))
        if e is None or org not in feeds:
            return {'error': 'No conozco esa empresa o no tiene tienda/portal conectado.'}
        feed = feeds[org]
        from app import eliot_company_db as company_db
        if feed.get('kind') == 'database' or feed.get('db_url'):
            payload, err = company_db.summary(feed)
            if err or not payload:
                return {'empresa': e['company'], 'estado': 'sin_datos', 'detalle': err or 'No pude leer la base.'}
            agentes = []
            graves = 0
            for a in (payload.get('agentes') or [])[:12]:
                if not isinstance(a, dict):
                    continue
                avisos = a.get('avisos') or []
                if a.get('estado') == 'error':
                    graves += 1
                agentes.append({
                    'nombre': a.get('nombre') or a.get('id'),
                    'estado': a.get('estado'),
                    'avisos': [
                        {'titulo': n.get('titulo'), 'propuesta': n.get('propuesta'), 'n': n.get('n'), 'clave': n.get('clave')}
                        for n in avisos[:4] if isinstance(n, dict)
                    ],
                })
            return {
                'empresa': e['company'], 'estado': 'ok' if graves == 0 else 'con_errores',
                'vigilantes_con_error': graves, 'agentes': agentes,
                'nota': 'Solo lectura. Si hay errores, propone encargo_oficina de diagnóstico y pide sí.',
            }
        # Portal HTTP: reutilizar avisos abiertos.
        avisos = []
        for n in sorted(notifier_mod.notices_of(e).values(), key=lambda x: notifier_mod.RANK[x['level']]):
            title, proposal = notifier_mod.copy_for(n['code'], n['count'], n)
            avisos.append({'gravedad': n['level'], 'aviso': title, 'casos': n['count'], 'propuesta': proposal})
        return {'empresa': e['company'], 'estado': 'portal', 'avisos': avisos[:20],
                'nota': 'Esta empresa usa portal HTTP; no hay MySQL directo en Freddy.'}
    if name == 'memoria_empresa':
        org, e = _find(notifier, args.get('empresa'))
        if e is None:
            return {'error': 'No conozco esa empresa. Usa «empresas» para ver los nombres.'}
        items = load_company_memory(org)
        clave = args.get('clave')
        if clave in MEMORY_KEYS:
            items = [m for m in items if m['key'] == clave]
        if not items:
            return {
                'empresa': e['company'], 'memoria': [],
                'nota': 'Todavía no hay memoria guardada. Puedes proponer guardar_memoria (faq, brand_tone…).',
            }
        return {
            'empresa': e['company'],
            'memoria': [{'clave': m['key'], 'etiqueta': MEMORY_LABELS.get(m['key'], m['key']), 'contenido': m['content']} for m in items],
        }
    if name == 'aprender_tienda':
        org, e = _find(notifier, args.get('empresa'))
        if e is None or org not in feeds:
            return {'error': 'No conozco esa empresa o no tiene tienda/portal conectado.'}
        return learn_from_store(feeds.get(org), org, e['company'])
    return {'error': 'Herramienta desconocida.'}


# ---------- Conversación ----------
class Chat:
    def __init__(self, notifier, client=None, now=time.time, context=None, actions=False):
        self.actions = actions     # Telegram del jefe y Director virtual web (salvo ELIOT_FREDDY_ACTIONS=off)
        self.pending = None        # la acción propuesta que espera su «sí»: {'feed','payload','resumen','until','company'}
        self.context = context     # dónde está hablando (p. ej. la oficina de una empresa en la web); se añade a las instrucciones
        self.private = False       # la última respuesta usó datos de clientes
        self.cancelled = False     # el último mensaje canceló una acción pendiente
        self.busy = threading.Lock()
        self.notifier, self.now = notifier, now
        self.client = client or anthropic.Anthropic()
        self.history = []          # [(instante, role, texto)]
        self.day, self.count, self.exhausted_month, self.lookups = None, 0, None, 0

    def _budget(self):
        """(empresa que paga, gasto del mes, tope) según lo último que dijo su agente de atención."""
        with self.notifier.lock:
            visible = set(self.notifier.last)
        feeds = {org: feed for org, _name, feed in notifier_mod.companies() if org in visible}
        for org, e in _known(self.notifier):
            for a in e['summary'].get('agents', []):
                m = a.get('month') if isinstance(a.get('month'), dict) else None
                if m and m.get('cap_usd') is not None and org in feeds:
                    return feeds, org, m.get('spent_usd') or 0.0, m['cap_usd'], m.get('month')
        return feeds, None, 0.0, None, None

    def ask(self, text):
        with self.busy:   # una pregunta cada vez por conversación
            return self._ask(text)

    def confirm(self, text):
        """Si hay una acción esperando: con un «sí» claro se ejecuta; con cualquier otra cosa se cancela. Lo decide el código, no el modelo.

        Devuelve la respuesta para el jefe, o None si no había nada pendiente (o se canceló y el mensaje debe atenderse normal).
        """
        with self.busy:
            p, self.pending = self.pending, None
            if p is None:
                return None
            now = self.now()
            yes = _said_yes(text)
            if now > p['until']:
                return 'Jefe, esa acción ha caducado (pasaron más de dos minutos). No he hecho nada; pídemela otra vez si la quieres.' if yes else None
            if not yes:
                self.cancelled = True
                return None
            kind = p.get('kind') or 'portal'
            if kind == 'office_spawn':
                reply = self._run_office_spawn(p)
            elif kind == 'office_reset':
                reply = self._run_office_reset(p)
            elif kind == 'store_improve':
                reply = self._run_store_improve(p)
            elif kind == 'memory_save':
                ok, msg = save_company_memory(p['org'], p['key'], p['content'])
                reply = ('✅ ' + msg) if ok else ('Jefe, no he guardado nada: ' + msg)
            else:
                result = act_on_portal(p['feed'], {**p['payload'], 'modo': 'ejecutar'})
                if result is None:
                    reply = 'Jefe, el portal no me ha contestado. No doy la acción por hecha: compruébalo en el panel antes de repetirla.'
                elif result['ok'] and result['hecho']:
                    reply = '✅ ' + result['resumen']
                else:
                    reply = '⚠️ No se ha hecho. ' + result['resumen']
            self.history += [(now, 'user', text), (now, 'assistant', reply)]
            return reply

    def _run_office_reset(self, p):
        try:
            from app import eliot_office_spawn as spawn
            result = spawn.reset_office_tasks(p['org'])
        except Exception:
            return '⚠️ No pude limpiar las tareas. Prueba otra vez en un momento.'
        if result.get('reason') == 'no_db':
            return '⚠️ No hay conexión admin a la base para limpiar la oficina.'
        if result.get('reason'):
            return f"⚠️ Limpieza incompleta ({result.get('reason')})."
        n = int(result.get('cancelled') or 0)
        idle = int(result.get('workers_idle') or 0)
        return (f"✅ Oficina limpia: {n} tarea(s) cancelada(s), {idle} trabajador(es) a idle. "
                "Ya puedes pedir mejoras o encargos de nuevo.")

    def _run_office_spawn(self, p):
        try:
            from app import eliot_office_spawn as spawn
            from app import eliot_auto_analysis as auto
            started = spawn.spawn_and_start(
                p['org'], str(p.get('title') or 'Encargo')[:160], str(p.get('detail') or '')[:200],
                worker_id=p.get('worker_id'),
            )
        except Exception:
            return '⚠️ No pude arrancar el encargo en la oficina. Prueba desde Tareas.'
        why = ''
        try:
            why = auto.explain_reason(started.get('reason'))
        except Exception:
            why = str(started.get('reason') or '')
        if started.get('execution_started') and started.get('run_status') == 'completed':
            who = f", trabajador {started.get('worker_id')}" if started.get('worker_id') else ''
            return (f"✅ Oficina: trabajo REAL hecho (tarea {started.get('task_id')}, "
                    f"borrador completado{who}). Ábrelo en Tareas / Oficina.")
        if started.get('execution_started'):
            who = f", trabajador {started.get('worker_id')}" if started.get('worker_id') else ''
            note = f" ({why})" if why else ''
            return (f"✅ Oficina: encargo en marcha (tarea {started.get('task_id')}, "
                    f"{started.get('run_status')}{who}){note}. Síguelo en Tareas / Oficina.")
        if started.get('task_id'):
            return (f"⚠️ Oficina: tarea {started.get('task_id')} creada, pero el borrador no arrancó"
                    f"{': ' + why if why else ''}. Revisa Tareas y el ejecutor.")
        return f"⚠️ No pude crear el encargo{': ' + why if why else ''}."

    def _resolve_empresa(self, empresa, feeds):
        org, e = _find(self.notifier, empresa)
        if e is None:
            wanted = notifier_mod._plain(empresa or '')
            for o, name, _feed in notifier_mod.companies():
                if notifier_mod._plain(name) == wanted or (wanted and wanted in notifier_mod._plain(name)):
                    org, e = o, {'company': name, 'summary': {}}
                    break
            if e is None and getattr(self, 'web_org', None):
                org, e = self.web_org, {'company': str(empresa or 'Empresa'), 'summary': {}}
        return org, e

    def _run_store_improve(self, p):
        from app import eliot_company_db as company_db
        from app import eliot_store_improve as improve
        result = company_db.act(p['feed'], {**p['payload'], 'modo': 'ejecutar'})
        if not result:
            return '⚠️ La empresa no confirmó la mejora. No doy nada por hecho.'
        if not (result.get('ok') and result.get('hecho')):
            return '⚠️ No se ha hecho. ' + str(result.get('resumen') or '')
        note = improve.format_applied_report(
            company=str(p.get('company') or 'Tienda'),
            payload=p.get('payload') or {},
            result=result,
            why=str(p.get('why') or ''),
            before=p.get('before'),
            feed=p.get('feed') if isinstance(p.get('feed'), dict) else None,
        )
        try:
            improve.log_applied_change(p.get('feed') or {}, p.get('payload') or {}, result)
        except Exception:
            pass
        org = p.get('org')
        pl = p.get('payload') if isinstance(p.get('payload'), dict) else {}
        if org:
            try:
                from app import eliot_office_spawn as spawn
                if pl.get('accion') in ('settings_set', 'ftp_patch'):
                    spawn.close_applied_pending_reviews(org)
                    titulo, detalle = improve._office_title_from_payload(pl)
                    started = spawn.record_applied_complete(org, titulo, detalle)
                    if started.get('task_id'):
                        note += f"\n\nOficina: cambio anotado como hecho (tarea {started.get('task_id')})."
                else:
                    titulo, detalle = improve._office_title_from_payload(pl)
                    started = spawn.spawn_and_start(org, titulo, detalle)
                    if started.get('execution_started'):
                        note += f"\n\nOficina: encargo arrancado (tarea {started.get('task_id')})."
            except Exception:
                note += '\n\nOficina: no pude sincronizar el encargo.'
        return note

    def _propose(self, args, feeds, now):
        org, e = _find(self.notifier, args.get('empresa'))
        if e is None or org not in feeds:
            return {'error': 'No conozco esa empresa o no tiene portal conectado. Usa «empresas» para ver los nombres.'}
        own = e['summary'].get('actions') or []
        allowed = own if own else ACTIONS
        if args.get('accion') not in allowed:
            return {'error': 'Esa acción no existe en esa empresa. Tiene: ' + ', '.join(allowed) + '.'}
        extra = args.get('datos') if isinstance(args.get('datos'), dict) else {}
        payload = {**{str(k)[:30]: str(v)[:600] for k, v in list(extra.items())[:8] if re.fullmatch(r'[a-z_]{1,30}', str(k)) and str(k) not in ('modo', 'accion', 'client_id')},
                   'accion': args['accion'], **{k: args[k] for k in ACTION_FIELDS if k in args and isinstance(args[k], (str, bool))}}
        preview = act_on_portal(feeds[org], {**payload, 'modo': 'previa'})
        if preview is None:
            return {'error': 'El portal de esa empresa no ha contestado. No hay nada pendiente.'}
        if not preview['ok']:
            return {'no_se_puede': preview['resumen']}
        if 'client_id' in preview:   # el segundo paso va al mismo cliente que se enseñó, no a una búsqueda nueva
            payload = {k: v for k, v in payload.items() if k != 'buscar'} | {'client_id': preview['client_id']}
        self.pending = {'kind': 'portal', 'feed': feeds[org], 'payload': payload, 'resumen': preview['resumen'],
                        'until': now + CONFIRM_SECONDS, 'company': e['company']}
        return {'pendiente_de_confirmar': True, 'empresa': e['company'], 'resumen': preview['resumen'],
                'instruccion': 'Copia este resumen al jefe tal cual y pregúntale: «¿Lo hago? Responde sí.». No está hecho todavía.'}

    def _propose_start(self, args, feeds, now):
        org, e = self._resolve_empresa(args.get('empresa'), feeds)
        if e is None:
            return {'error': 'No conozco esa empresa. Usa «empresas» para ver los nombres.'}
        tipo = args.get('tipo')
        company = e['company']
        feed = feeds.get(org) if org else None
        if tipo == 'encargo_oficina':
            if not org:
                return {'error': 'No tengo el id de la empresa para crear el encargo.'}
            titulo = str(args.get('titulo') or '').strip()
            if not (20 <= len(titulo) <= 160):
                return {'error': 'Para encargo_oficina hace falta un título claro (20-160 caracteres).'}
            detalle = str(args.get('detalle') or '')[:900]
            worker_id = args.get('worker_id')
            worker_label = str(args.get('trabajador') or '').strip()
            if worker_label and not worker_id:
                from app import eliot_office_spawn as spawn
                found = spawn.find_worker_by_name(org, worker_label)
                if not found:
                    return {'error': f'No encontré un trabajador único llamado «{worker_label[:40]}».'}
                worker_id, _dept, worker_label = found
            who = f' con {worker_label}' if worker_label else ' con el agente disponible'
            resumen = (
                f'Voy a crear en la oficina el encargo «{titulo[:80]}» y arrancar el borrador automático'
                f'{who}.'
            )
            self.pending = {
                'kind': 'office_spawn', 'org': org, 'title': titulo, 'detail': detalle,
                'worker_id': worker_id, 'resumen': resumen, 'until': now + CONFIRM_SECONDS, 'company': company,
            }
            return {'pendiente_de_confirmar': True, 'empresa': company, 'resumen': resumen,
                    'instruccion': 'Copia el resumen y pregunta: «¿Lo hago? Responde sí o hazlo.». No está hecho todavía.'}
        if tipo == 'mejora_tienda':
            from app import eliot_store_improve as improve
            if org not in (feeds or {}) or not feed:
                return {'error': 'Esta empresa no tiene portal/tienda conectados para mejoras.'}
            if not improve.writes_enabled():
                return {'error': 'Las escrituras de tienda están apagadas (ELIOT_COMPANY_DB_WRITES). Actívalas en Railway.'}
            if not (feed.get('actions') or {}):
                return {'error': 'Esta empresa no tiene acciones de mejora configuradas (perfil custom + writes).'}
            summary = e.get('summary') if isinstance(e.get('summary'), dict) else {}
            proposals = improve.draft_proposals(summary, company, feed=feed)
            if not proposals:
                return {'error': 'No hay una mejora aplicable ahora mismo.'}
            prop = proposals[0]
            payload = {
                'accion': prop['accion'],
                **{k: v for k, v in (prop.get('datos') or {}).items() if isinstance(k, str)},
            }
            from app import eliot_company_db as company_db
            preview = company_db.act(feed, {**payload, 'modo': 'previa'})
            if not preview or not preview.get('ok'):
                return {'error': (preview or {}).get('resumen') or 'No pude preparar la mejora.'}
            before = None
            if prop.get('accion') == 'settings_set':
                before = improve.read_setting_value(feed, str((prop.get('datos') or {}).get('clave') or ''))
            why = str(prop.get('resumen') or '')
            resumen = (why + '\n\n' if why else '') + preview['resumen']
            self.pending = {
                'kind': 'store_improve', 'feed': feed, 'payload': payload, 'org': org,
                'why': why, 'before': before, 'resumen': resumen,
                'until': now + CONFIRM_SECONDS, 'company': company,
            }
            return {'pendiente_de_confirmar': True, 'empresa': company, 'resumen': resumen,
                    'instruccion': 'Copia el resumen y pregunta: «¿Lo hago? Responde sí o hazlo.». No está hecho todavía.'}
        return {'error': 'tipo debe ser mejora_tienda o encargo_oficina.'}

    def _propose_assign(self, args, feeds, now):
        titulo = str(args.get('titulo') or '').strip()
        if not (20 <= len(titulo) <= 160):
            return {'error': 'Hace falta un título claro (20-160 caracteres).'}
        return self._propose_start({
            'empresa': args.get('empresa'), 'tipo': 'encargo_oficina', 'titulo': titulo,
            'detalle': args.get('detalle'), 'trabajador': args.get('trabajador'),
        }, feeds, now)

    def _propose_worker(self, args, feeds, now):
        titulo = str(args.get('titulo') or '').strip()
        if not (20 <= len(titulo) <= 160):
            empresa = str(args.get('empresa') or 'empresa')[:40]
            titulo = f'Poner en marcha trabajo operativo · {empresa}'[:160]
        return self._propose_start({
            'empresa': args.get('empresa'), 'tipo': 'encargo_oficina', 'titulo': titulo,
            'detalle': args.get('detalle') or 'Arranque pedido por el jefe',
            'trabajador': args.get('trabajador'),
        }, feeds, now)

    def _handle_write_tool(self, name, args, feeds, now):
        args = args if isinstance(args, dict) else {}
        if name == 'arrancar_trabajo':
            return self._propose_start(args, feeds, now)
        if name == 'proponer_accion':
            return self._propose(args, feeds, now)
        if name == 'asignar_tarea':
            return self._propose_assign(args, feeds, now)
        if name == 'arrancar_trabajador':
            return self._propose_worker(args, feeds, now)
        if name == 'responder_chat_tienda':
            return self._propose({
                'empresa': args.get('empresa'), 'accion': 'responder',
                'buscar': args.get('buscar'), 'mensaje': args.get('mensaje'),
            }, feeds, now)
        if name == 'lanzar_mejora':
            return self._propose_start({
                'empresa': args.get('empresa'), 'tipo': 'mejora_tienda', 'detalle': args.get('detalle'),
            }, feeds, now)
        if name == 'limpiar_oficina':
            return self._propose_office_reset(args, feeds, now)
        if name == 'organizar_atencion':
            return self._propose_organize(args, feeds, now)
        if name == 'guardar_memoria':
            return self._propose_memory(args, feeds, now)
        return {'error': 'Acción desconocida.'}

    def _propose_organize(self, args, feeds, now):
        org, e = self._resolve_empresa(args.get('empresa'), feeds)
        if e is None or not org:
            return {'error': 'Empresa no encontrada o sin acceso.'}
        horas = args.get('horas') if args.get('horas') in (6, 24, 72, 168) else 24
        incidencias = None
        if org in feeds:
            incidencias = ask_portal(feeds[org], 'incidencias', {'horas': horas})
        n = 0
        resumen_casos = ''
        if isinstance(incidencias, dict):
            casos = incidencias.get('casos') or incidencias.get('items') or incidencias.get('incidencias')
            if isinstance(casos, list):
                n = len(casos)
                bits = []
                for c in casos[:8]:
                    if not isinstance(c, dict):
                        continue
                    quien = c.get('cliente') or c.get('nombre') or c.get('usuario') or c.get('ref') or 'cliente'
                    motivo = c.get('motivo') or c.get('estado') or c.get('tipo') or 'pendiente'
                    bits.append(f"{quien}: {motivo}")
                resumen_casos = '; '.join(bits)[:500]
            elif isinstance(incidencias.get('total'), (int, float)):
                n = int(incidencias['total'])
        mem = load_company_memory(org)
        mem_hint = ', '.join(MEMORY_LABELS.get(m['key'], m['key']) for m in mem[:4]) or 'sin FAQ guardada aún'
        extra = str(args.get('detalle') or '').strip()[:300]
        titulo = f'Preparar respuestas a chats pendientes · {e["company"]}'[:160]
        if len(titulo) < 20:
            titulo = 'Preparar respuestas a chats de clientes'
        detalle = (
            f'Atención a clientes ({horas}h). Casos abiertos: {n}. '
            f'Memoria disponible: {mem_hint}. '
            'Redacta borradores con tono de marca y hechos verificados; no envíes al cliente: el jefe confirma el envío.'
        )
        if resumen_casos:
            detalle += ' Casos: ' + resumen_casos
        if extra:
            detalle += ' ' + extra
        return self._propose_start({
            'empresa': e['company'], 'tipo': 'encargo_oficina', 'titulo': titulo,
            'detalle': detalle[:900], 'trabajador': args.get('trabajador'),
        }, feeds, now)

    def _propose_memory(self, args, feeds, now):
        org, e = self._resolve_empresa(args.get('empresa'), feeds)
        if e is None or not org:
            return {'error': 'Empresa no encontrada o sin acceso.'}
        key = args.get('clave')
        content = str(args.get('contenido') or '').strip()
        if key not in MEMORY_KEYS:
            return {'error': 'Clave no válida. Usa: ' + ', '.join(MEMORY_KEYS)}
        if not (1 <= len(content) <= 2000):
            return {'error': 'El contenido debe tener entre 1 y 2000 caracteres.'}
        label = MEMORY_LABELS.get(key, key)
        resumen = f'Voy a guardar en la memoria de «{e["company"]}» la clave «{label}»:\n«{content[:400]}»'
        self.pending = {
            'kind': 'memory_save', 'org': org, 'company': e['company'],
            'key': key, 'content': content, 'resumen': resumen, 'until': now + CONFIRM_SECONDS,
        }
        return {'pendiente_de_confirmar': True, 'empresa': e['company'], 'resumen': resumen,
                'instruccion': 'Copia el resumen y pregunta: «¿Lo hago? Responde sí o hazlo.». No está guardado todavía.'}

    def _propose_office_reset(self, args, feeds, now):
        org, e = self._resolve_empresa(args.get('empresa'), feeds)
        if e is None or not org:
            return {'error': 'Empresa no encontrada o sin acceso.'}
        resumen = (
            f'Voy a cancelar las tareas abiertas de «{e["company"]}» (pending/running/failed/etc.), '
            'quitar los avisos «Te necesita» y dejar a los trabajadores en idle para empezar de nuevo. '
            'No borro el historial: quedan como canceladas.'
        )
        self.pending = {
            'kind': 'office_reset', 'org': org, 'company': e['company'],
            'resumen': resumen, 'until': now + CONFIRM_SECONDS,
        }
        return {'ok': True, 'resumen': resumen}

    def arm_start(self, text, company_hint=None):
        """Arranque determinista (sin LLM) cuando el jefe dice hazlo/aplica/asigna/…"""
        if not self.actions:
            return None
        feeds, _, _, _, _ = self._budget()
        empresa = company_hint
        if not empresa:
            known = _known(self.notifier)
            if len(known) == 1:
                empresa = known[0][1]['company']
            elif len(feeds) == 1:
                org = next(iter(feeds))
                empresa = next((e['company'] for o, e in known if o == org), None) or org
            elif getattr(self, 'web_org', None):
                empresa = company_hint or next((n for o, n, _f in notifier_mod.companies() if o == self.web_org), None)
            if not empresa:
                return 'Jefe, dime de qué empresa quieres que arranque el trabajo.'
        now = self.now()
        plain = _plain_said(text)
        raw = (text or '').strip()
        # Limpiar oficina / salir del bucle de tareas.
        if RESET_RE.search(plain) or RESET_RE.search(raw):
            org, e = self._resolve_empresa(empresa, feeds)
            if e is None or not org:
                return 'Jefe, no tengo la empresa para limpiar las tareas.'
            resumen = (
                f'Voy a cancelar las tareas abiertas de «{e["company"]}» (pending/running/failed/etc.), '
                'quitar los avisos «Te necesita» y dejar a los trabajadores en idle para empezar de nuevo. '
                'No borro el historial: quedan como canceladas.'
            )
            self.pending = {
                'kind': 'office_reset', 'org': org, 'company': e['company'],
                'resumen': resumen, 'until': now + CONFIRM_SECONDS,
            }
            return f"{resumen}\n\n¿Lo hago? Responde sí o hazlo."
        # Organizar atención / asignar cola de chats a un trabajador.
        if ATENCION_RE.search(plain) or ATENCION_RE.search(raw):
            out = self._propose_organize({'empresa': empresa, 'detalle': raw[:300]}, feeds, now)
            if out.get('error'):
                return 'No pude preparar la atención a clientes: ' + str(out['error'])
            resumen = out.get('resumen') or 'Voy a asignar la atención a clientes.'
            return f"{resumen}\n\n¿Lo hago? Responde sí o hazlo."
        # Responder chat: sin mensaje concreto no se puede armar; pedir datos.
        if CHAT_RE.search(plain) and not re.search(r'mejora|asign|trabajador|hazlo|aplic|organiza', plain):
            return ('Jefe, para responder un chat dime a quién (nombre, teléfono o pedido) y el mensaje. '
                    'Ejemplo: responde al cliente Ana: «Ya está resuelto». '
                    'Si quieres que un trabajador prepare la cola, di «organiza la atención».')
        # Diagnóstico BD → encargo con título de ops.
        if BD_RE.search(plain) and not re.search(r'mejora|settings|ftp', plain):
            titulo = f'Diagnosticar fallos MySQL y problemas de tienda · {empresa}'[:160]
            out = self._propose_start(
                {'empresa': empresa, 'tipo': 'encargo_oficina', 'titulo': titulo, 'detalle': raw[:200]},
                feeds, now,
            )
        elif ENCARGO_RE.search(plain) and not re.search(r'mejora|settings|tienda|ftp|apli(?:c|qu)', plain):
            titulo = re.sub(r'\s+', ' ', raw)[:160]
            if len(titulo) < 20:
                titulo = f'Seguimiento operativo y asignación de trabajo · {empresa}'[:160]
            out = self._propose_start(
                {'empresa': empresa, 'tipo': 'encargo_oficina', 'titulo': titulo, 'detalle': raw[:200]},
                feeds, now,
            )
        else:
            out = self._propose_start({'empresa': empresa, 'tipo': 'mejora_tienda'}, feeds, now) if feeds else {'error': 'sin feed'}
            if out.get('error'):
                titulo = f'Poner en marcha mejoras y seguimiento · {empresa}'[:160]
                out = self._propose_start(
                    {'empresa': empresa, 'tipo': 'encargo_oficina', 'titulo': titulo, 'detalle': raw[:200]},
                    feeds, now,
                )
        if out.get('error'):
            return 'No pude preparar el arranque: ' + str(out['error'])
        resumen = out.get('resumen') or 'Acción preparada.'
        return f"{resumen}\n\n¿Lo hago? Responde sí o hazlo."

    def _ask(self, text):
        self.private = False
        now = self.now()
        feeds, payer, spent, cap, month = self._budget()
        if cap is not None and (spent >= cap or self.exhausted_month == month):
            return f'Jefe, he llegado al tope de gasto de inteligencia artificial de este mes ({cap:g} $). Sigo atendiendo las órdenes fijas: avisos, estado, empresas y pedido.'
        day = time.strftime('%Y-%m-%d', time.gmtime(now))
        if day != self.day:
            self.day, self.count, self.lookups = day, 0, 0
        if self.count >= MAX_PER_DAY:
            return 'Jefe, hoy ya he atendido el máximo de preguntas con inteligencia artificial. Mañana vuelvo; mientras, puedes usar: avisos, estado, empresas y pedido.'
        self.count += 1
        self.history = [h for h in self.history if now - h[0] < HISTORY_TTL][-HISTORY:]
        messages = [{'role': role, 'content': content} for _t, role, content in self.history] + [{'role': 'user', 'content': text}]
        usd, reply, proposed = 0.0, None, False
        self.pending = None   # una pregunta nueva deja sin efecto cualquier acción que estuviera esperando
        try:
            for _ in range(MAX_TURNS):
                action_tools = ACTION_TOOLS_LIST if self.actions else []
                mem_ctx = ''
                if getattr(self, 'web_org', None):
                    mem_ctx = format_memory_block(load_company_memory(self.web_org))
                elif not self.context:
                    known = _known(self.notifier)[:2]
                    bits = []
                    for org_id, entry in known:
                        block = format_memory_block(load_company_memory(org_id))
                        if block:
                            bits.append(f'«{entry["company"]}»{block}')
                    mem_ctx = '\n'.join(bits)[:1600]
                system = SYSTEM + ('\n\n' + ACTIONS_PROMPT if self.actions else '') + ('\n\n' + self.context if self.context else '') + mem_ctx
                response = self.client.beta.messages.create(
                    model=MODEL, max_tokens=4000, system=system,
                    tools=TOOLS + action_tools, messages=messages,
                    output_config={'effort': 'low'},
                    betas=['server-side-fallback-2026-07-01'], fallbacks='default')
                usage = response.usage
                tokens_in = (getattr(usage, 'input_tokens', 0) or 0) + (getattr(usage, 'cache_creation_input_tokens', 0) or 0) + (getattr(usage, 'cache_read_input_tokens', 0) or 0)
                usd += (tokens_in * PRICE_IN + (getattr(usage, 'output_tokens', 0) or 0) * PRICE_OUT) / 1e6
                if response.stop_reason == 'refusal':
                    reply = 'No puedo ayudarte con eso.'
                    break
                if response.stop_reason == 'pause_turn':
                    messages.append({'role': 'assistant', 'content': response.content})
                    continue
                calls = [b for b in response.content if b.type == 'tool_use']
                if response.stop_reason != 'tool_use' or not calls:
                    reply = '\n'.join(b.text for b in response.content if b.type == 'text').strip() or None
                    break
                messages.append({'role': 'assistant', 'content': response.content})
                results = []
                for call in calls:
                    allowed = True
                    if call.name in CLIENT_TOOLS:
                        allowed, self.lookups = self.lookups < MAX_CLIENT_LOOKUPS, self.lookups + 1
                        self.private = self.private or allowed
                    if call.name in WRITE_TOOLS:
                        if not self.actions:
                            out = {'error': 'Desde aquí no se pueden hacer acciones.'}
                        elif proposed:
                            out = {'error': 'Solo una acción cada vez. Ya hay una pendiente de confirmar en esta respuesta.'}
                        else:
                            out = self._handle_write_tool(call.name, call.input if isinstance(call.input, dict) else {}, feeds, now)
                            proposed = 'pendiente_de_confirmar' in out
                    else:
                        out = run_tool(self.notifier, call.name, call.input, now, feeds, allowed)
                    results.append({'type': 'tool_result', 'tool_use_id': call.id, 'content': json.dumps(out, ensure_ascii=False)})
                messages.append({'role': 'user', 'content': results})
        except anthropic.RateLimitError:
            reply = 'Ahora mismo hay demasiadas consultas. Vuelve a preguntarme en un minuto.'
        except anthropic.APIStatusError:
            reply = 'No he podido pensar la respuesta ahora mismo. Prueba otra vez en un momento, o usa: avisos, estado, empresas.'
        except anthropic.APIConnectionError:
            reply = 'No he podido conectar con mi inteligencia artificial. Prueba otra vez en un momento.'
        if usd > 0 and payer:
            if report_spend(feeds[payer], usd):
                self.exhausted_month = month
        if reply is None:
            reply = 'No he conseguido cerrar la respuesta. Hazme la pregunta de forma más concreta.'
        self.history += [(now, 'user', text), (now, 'assistant', reply)]
        return reply[:3900]


# ---------- La misma conversación desde la web de La Factoría («Director virtual») ----------
class Scoped:
    """Vista limitada a las empresas del propietario. Puede sembrar una entrada aunque el notifier aún no la haya visto."""
    def __init__(self, notifier, orgs, seed=None):
        self._n = notifier
        self._orgs = {str(o) for o in orgs}
        self._seed = {str(k): v for k, v in (seed or {}).items()}
        self.lock = notifier.lock if notifier is not None else threading.Lock()

    @property
    def last(self):
        # No tomar self.lock aquí: _known/_budget ya lo sostienen (Lock no es reentrante).
        out = dict(self._seed)
        if self._n is not None:
            snapshot = dict(self._n.last)
            for k, v in snapshot.items():
                if str(k) in self._orgs:
                    out[str(k)] = v
        return {k: v for k, v in out.items() if k in self._orgs}


_web, _web_lock = {}, threading.Lock()
WEB_SESSIONS = 40


def web_answer(subject, organization_id, owner_orgs, question, snapshot=None, company_name=None):
    """Respuesta de Freddy para el propietario en la web, o None si aquí no hay nada que consultar.

    Devuelve (texto, usó_datos_de_clientes). «hazlo»/«aplica» funciona aunque el notifier de Telegram
    no tenga aún resumen de la empresa (si hace falta, siembra la entrada y arma sin LLM).
    """
    org = str(organization_id)
    owned = {str(o) for o in owner_orgs}
    if org not in owned:
        return None
    actions_on = os.getenv('ELIOT_FREDDY_ACTIONS') != 'off'
    q = (question or '')[:1000]
    # Confirmaciones (sí/hazlo) también cuentan: puede haber pending en la sesión web.
    start = actions_on and (_wants_start(q) or _said_yes(q))
    notifier = notifier_mod._notifier
    # Consultas normales: hace falta IA + notifier en marcha. Arrancar/confirmar no depende de eso.
    if not start:
        if notifier is None or not enabled():
            return None

    entry = None
    if notifier is not None:
        try:
            notifier.refresh()
        except Exception:
            pass
        with notifier.lock:
            entry = notifier.last.get(org) or notifier.last.get(organization_id)
    if not start and entry is None:
        return None

    company = None
    if entry:
        company = entry.get('company')
    if not company and isinstance(snapshot, dict):
        company = snapshot.get('empresa')
    if not company:
        company = company_name
    if not company:
        company = next((n for o, n, _f in notifier_mod.companies() if o == org), None)
    if not company:
        return (
            'Jefe, no tengo el nombre de la empresa en este contexto. Vuelve a abrir Director virtual desde la oficina.',
            False,
        ) if start else None

    seed = {
        org: {
            'company': company,
            'panel': (entry or {}).get('panel'),
            'at': time.time(),
            'summary': (entry or {}).get('summary') if entry else {'agents': []},
        }
    }
    context = (
        f"Ahora hablas con el jefe en la web de La Factoría (Director virtual), dentro de la oficina de «{company}». "
        'Si no nombra otra empresa, es esta. Aquí sí puedes usar listas cortas con guiones, pero no tablas. '
        'Si pide mejorar, asignar, organizar atención, poner a trabajar, responder chat o problemas de BD: usa las herramientas de acción. '
        'Nunca digas que no puedes aplicar cambios desde aquí. '
        'Para contestar bien a clientes: memoria_empresa + aprender_tienda + conversacion/incidencias; luego responder_chat_tienda u organizar_atencion.'
    )
    context += format_memory_block(load_company_memory(org))
    context += office_context(snapshot)
    key = (subject, org)
    with _web_lock:
        chat = _web.get(key)
        if chat is None:
            if len(_web) >= WEB_SESSIONS:
                _web.pop(next(iter(_web)))
            chat = _web[key] = Chat(Scoped(notifier, owned, seed=seed), actions=actions_on)
        else:
            # Refrescar semilla por si el notifier aún no conoce la empresa.
            chat.notifier = Scoped(notifier, owned, seed=seed)
        chat.context = context
        chat.actions = actions_on
        chat.web_org = org
    # 1) Confirmar. 2) Armar hazlo/aplica/apliques sin LLM (el modelo se niega si llega a ask). 3) Conversar.
    done = chat.confirm(q)
    if done is not None:
        return done, chat.private
    if _wants_start(q):
        if not chat.actions:
            return ('Jefe, las acciones de Freddy están apagadas (ELIOT_FREDDY_ACTIONS). Actívalas en Railway.', False)
        armed = chat.arm_start(q, company_hint=company)
        if armed:
            chat.history += [(chat.now(), 'user', q), (chat.now(), 'assistant', armed)]
            return armed, chat.private
    if not enabled():
        return None
    return chat.ask(q), chat.private
