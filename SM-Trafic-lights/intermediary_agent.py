import asyncio
import json
from spade.agent import Agent
from spade.behaviour import CyclicBehaviour, PeriodicBehaviour
from spade.message import Message
from spade.template import Template
import config
from traffic_light_agent import TrafficLightAgent
import time

class IntermediaryAgent(Agent):

    async def setup(self):
        print(f"[{self.name}] 🧠 Intermediário iniciado")

        # PRESSÃO CONTÍNUA (NOVA LÓGICA)
        self.pressure_by_light = {}     # {jid: pressure}
        self.direction_by_light = {}    # {jid: "A"/"B"}
        self.active_green = None        # quem está atualmente verde

        self.last_switch_time = time.time()  # Inicializa o cronómetro -- Initialize the timer

        self.traffic_lights = []

        # Flag de sincronização de arranque — espelha a do TrafficLightAgent.
        # O Balancer não toma nenhuma decisão enquanto esta flag for False,
        # evitando GRANTs prematuros enquanto o main.py ainda está a registar
        # os restantes cruzamentos no servidor XMPP.
        self.simulation_ready = False

        self.add_behaviour(self.ReceiveTelemetry())
        self.add_behaviour(self.Balancer(period=1))  # 🔥 decisão contínua

        # Template: Filtra e encaminha apenas as mensagens "request" para o comportamento de Mapas -- Filter and route only "request" messages to the Maps behaviour
        template_map = Template()
        template_map.set_metadata("performative", "request")
        self.add_behaviour(self.MapIntegrationBehaviour(), template_map)

        await self.create_agents()

    # ================= CRIAÇÃO ================= -- Creation
    async def create_agents(self):
        # Se o orquestrador injetou semaphore_configs, usa-os.
        # Caso contrário, cai no comportamento legado (varrer config.MAP).
        injected = getattr(self, 'semaphore_configs', None)

        if injected is not None:
            for sem in injected:
                jid   = sem['jid']
                agent = TrafficLightAgent(jid, config.PASSWORD, verify_security=False)
                agent.position        = sem['position']
                agent.direction       = sem['group']      # 'A' (H) ou 'B' (V)
                agent.intermediary_jid = str(self.jid)
                agent.next_light      = sem['next_light']

                await agent.start(auto_register=True)

                self.traffic_lights.append(agent)
                self.direction_by_light[jid] = agent.direction

                print(f"🚦 Criado {jid} em {sem['position']} "
                      f"dir={sem['direction']} grupo={sem['group']} "
                      f"próximo={sem['next_light']}")
            return

        # ── Legado: varrer config.MAP à procura de 'T' ───────────────────────
        count = 1
        for i in range(len(config.MAP)):
            for j in range(len(config.MAP[i])):
                if config.MAP[i][j] == 'T':
                    jid = f"semaforo{count}@{config.XMPP_DOMAIN}"

                    agent = TrafficLightAgent(jid, config.PASSWORD, verify_security=False)
                    agent.position        = (i, j)
                    agent.direction       = "A" if count % 2 == 0 else "B"
                    agent.intermediary_jid = str(self.jid)
                    agent.next_light      = None

                    await agent.start(auto_register=True)

                    self.traffic_lights.append(agent)
                    self.direction_by_light[jid] = agent.direction

                    print(f"🚦 Criado {jid} em ({i},{j})")
                    count += 1

        # liga sequência (onda simples) -- link sequence (simple wave)
        for i in range(len(self.traffic_lights) - 1):
            self.traffic_lights[i].next_light = str(self.traffic_lights[i + 1].jid)

    # ================= PARAGEM LIMPA =================
    async def stop_all(self):
        for agent in self.traffic_lights:
            await agent.stop()

    # ================= TELEMETRIA ================= -- Telemetry
    class ReceiveTelemetry(CyclicBehaviour):
        async def run(self):
            msg = await self.receive(timeout=2)

            if msg:
                data = json.loads(msg.body)
                sender = str(msg.sender)

                # Aceita tanto 'traffic_report' como 'heartbeat' -- Accept both 'traffic_report' and 'heartbeat'
                if data.get("type") in ["traffic_report", "heartbeat"]:
                    # 🔥 Tenta ir buscar o 'pressure'. Se não existir, tenta o 'score'. Se não houver nenhum, assume 0. -- Try to get 'pressure'. If it doesn't exist, try 'score'. If neither exists, assume 0.
                    pressao = data.get("pressure", data.get("score", 0))

                    self.agent.pressure_by_light[sender] = pressao

                    print(f"[INTERMEDIÁRIO] 📡 {sender} pressão={pressao} fila={data.get('waiting',0)}")

    # ================= BALANCEADOR CONTÍNUO ================= -- Continuous Balancer
    class Balancer(PeriodicBehaviour):
        async def run(self):

            if not self.agent.simulation_ready:
                return  # aguarda o tiro de partida do Orquestrador

            if len(self.agent.pressure_by_light) == 0:
                return

            # Somar pressão por direção -- Sum pressure by direction
            pressure_A = 0
            pressure_B = 0

            for jid, pressure in self.agent.pressure_by_light.items():
                direction = self.agent.direction_by_light.get(jid)

                if direction == "A":
                    pressure_A += pressure
                else:
                    pressure_B += pressure

            print(f"\n[INTERMEDIÁRIO {self.agent.name}] ⚖️ A={pressure_A} vs B={pressure_B}")

            # Arranque inicial (Dar o verde à direção A) -- Initial start (Give green to direction A)
            if self.agent.active_green is None:
                self.agent.active_green = "A"
                self.agent.last_switch_time = time.time()
                await self.send_decision("A")
                return

            # Verificar Tempo Mínimo (Efeito Zeno) -- Check Minimum Time (Zeno Effect)
            tempo_decorrido = time.time() - self.agent.last_switch_time
            if tempo_decorrido < config.MIN_GREEN_TIME:
                return # Ainda não passou o tempo mínimo, sai e não muda nada -- Minimum time hasn't passed yet, exit and don't change anything

            # Decisão contínua com Margem de Pressão (Histerese) -- Continuous decision with Pressure Margin (Hysteresis)
            pressao_verde = pressure_A if self.agent.active_green == "A" else pressure_B
            pressao_vermelha = pressure_B if self.agent.active_green == "A" else pressure_A
            direcao_vermelha = "B" if self.agent.active_green == "A" else "A"

            # O vermelho só "rouba" o verde se tiver pressão suficiente para bater a margem -- The red only "steals" the green if it has enough pressure to beat the margin
            if pressao_vermelha > (pressao_verde + config.PRESSURE_MARGIN):
                print(f"[INTERMEDIÁRIO] 🔁 mudança: {self.agent.active_green} → {direcao_vermelha}")
                self.agent.active_green = direcao_vermelha
                self.agent.last_switch_time = time.time()

                # enviar comandos -- send commands
                await self.send_decision(direcao_vermelha)

        # ================= ENVIAR DECISÃO ================= -- Send Decision
        async def send_decision(self, winner_direction):

            # NOTA: Corrigido para self.agent.direction_by_light
            for jid, direction in self.agent.direction_by_light.items():

                msg = Message(to=jid)
                msg.set_metadata("performative", "request")

                if direction == winner_direction:
                    msg.body = json.dumps({"type": "grant"})
                else:
                    msg.body = json.dumps({"type": "deny"})

                await self.send(msg)
