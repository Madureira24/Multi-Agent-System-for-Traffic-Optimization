import asyncio
import json
import time
from spade.agent import Agent
from spade.behaviour import FSMBehaviour, State, CyclicBehaviour, PeriodicBehaviour
from spade.message import Message
from spade.template import Template
import config

# Segundos sem resposta antes de descartar um veículo autorizado.
# Pode ser substituído por config.VEHICLE_TIMEOUT se definido.
VEHICLE_TIMEOUT = getattr(config, "VEHICLE_TIMEOUT", 10)


class TrafficLightAgent(Agent):
# Inicialização do agente semáforo.
    async def setup(self):
        print(f"[{self.name}] 🚦 iniciado em {getattr(self, 'position', 'Desconhecido')}")

        self.waiting_list    = []
        self.wait_bonus      = 0
        self.priority_weight = 0
        self.force_green     = False
        self.force_red       = False

        # Estatísticas de passagem — por tipo de veículo e fase
        self.passed_green_cars   = 0
        self.passed_green_buses  = 0
        self.passed_yellow_cars  = 0
        self.passed_yellow_buses = 0
        self.passed_red          = 0   # infrações

        # Fase atual do semáforo
        self.current_color = "RED"

        # Flag de sincronização de arranque.
        # Permanece False até o main.py confirmar que TODOS os agentes
        # estão registados. Enquanto False, o HeartbeatBehaviour faz return
        # imediato — sem telemetria prematura nos Intermediários.
        self.simulation_ready = False

        # Dicionário de subscritores: { sim_id → xmpp_jid }
        self.vehicle_subscribers = {}

        # ── Handshake assíncrono ──────────────────────────────────────────────
        # current_authorized_vehicle: sim_id do veículo a quem foi enviado
        # GRANT_PASS. Enquanto não for None, o escoamento fica bloqueado.
        # authorization_timestamp: time.time() do envio do GRANT_PASS —
        # usado para detetar e resolver deadlocks por timeout.
        self.current_authorized_vehicle = None
        self.authorization_timestamp    = None

        # Ensure default variables if not set by intermediary
        self.direction        = getattr(self, "direction",       config.DIRECTION)
        self.intermediary_jid = getattr(self, "intermediary_jid", f"intermediario@{config.XMPP_DOMAIN}")
        self.next_light       = getattr(self, "next_light",       None)

        fsm = FSMBehaviour()
        fsm.add_state(name="RED",        state=self.RedState(),        initial=True)
        fsm.add_state(name="GREEN",      state=self.GreenState())
        fsm.add_state(name="YELLOW",     state=self.YellowState())
        fsm.add_state(name="TRANSITION", state=self.TransitionState())

        fsm.add_transition("RED",        "TRANSITION")
        fsm.add_transition("RED",        "RED")        # perde o bid
        fsm.add_transition("TRANSITION", "GREEN")
        fsm.add_transition("GREEN",      "YELLOW")
        fsm.add_transition("YELLOW",     "RED")

        self.add_behaviour(fsm)
        self.add_behaviour(self.ListenBehaviour())

        # VehicleSubscribeBehaviour: chegada física do veículo (sempre enfileira)
        template_sub = Template()
        template_sub.set_metadata("performative", "subscribe")
        self.add_behaviour(self.VehicleSubscribeBehaviour(), template_sub)

        # VehicleUnsubscribeBehaviour: confirmação de travessia pelo veículo
        template_unsub = Template()
        template_unsub.set_metadata("performative", "unsubscribe")
        self.add_behaviour(self.VehicleUnsubscribeBehaviour(), template_unsub)

        # Relatórios estatísticos (Dashboard)
        self.add_behaviour(self.ReportBehaviour(period=10))

        # Heartbeat (telemetria contínua)
        self.add_behaviour(self.HeartbeatBehaviour(period=2))

    # ================= ONDA VERDE =================

    def get_forward_light(self):
        return self.next_light

    # ================= HEURÍSTICA =================

    def queue_pressure(self):
        """Pressão ponderada: CAR = 1 ponto, BUS = 2 pontos."""
        return sum(2 if v.startswith("BUS_") else 1 for v in self.waiting_list)

    def calculate_score(self):
        """Score = (Pressão ponderada × RED_TIME) + bónus acumulados."""
        return (self.queue_pressure() * config.RED_TIME) + self.wait_bonus + self.priority_weight

    # ================= UTILITÁRIOS DE ESCOAMENTO =================

    @staticmethod
    async def _drain_one(state, phase: str):
        """
        Autoriza o primeiro veículo da fila a cruzar, enviando-lhe GRANT_PASS.
        Regista o timestamp para deteção de timeout.
        Se o veículo não tiver JID (edge-case), remove-o silenciosamente.
        Deve ser chamado apenas quando current_authorized_vehicle is None.
        """
        agent      = state.agent
        vehicle_id = agent.waiting_list[0]   # peek — sem pop
        sub_jid    = agent.vehicle_subscribers.get(vehicle_id)

        if sub_jid:
            grant = Message(to=sub_jid)
            grant.set_metadata("performative", "inform")
            grant.body = json.dumps({
                "event": "GRANT_PASS",
                "id":    vehicle_id,
                "light": agent.name,
                "phase": phase,
            })
            await state.send(grant)
            agent.current_authorized_vehicle = vehicle_id
            agent.authorization_timestamp    = time.time()
            print(f"[{agent.name}] ✅ GRANT_PASS → {vehicle_id} ({phase})")
        else:
            # Não deveria acontecer com o novo protocolo, mas por robustez:
            agent.waiting_list.pop(0)
            print(f"[{agent.name}] ⚠️ {vehicle_id} sem JID registado — removido da fila")

    @staticmethod
    def _check_timeout(agent):
        """
        Se o veículo autorizado não confirmou dentro de VEHICLE_TIMEOUT segundos,
        força a sua remoção da fila e liberta o slot para o próximo.
        """
        if agent.current_authorized_vehicle is None:
            return
        elapsed = time.time() - agent.authorization_timestamp
        if elapsed <= VEHICLE_TIMEOUT:
            return

        vid = agent.current_authorized_vehicle
        print(f"[{agent.name}] ⏱️ Timeout: {vid} não confirmou em {VEHICLE_TIMEOUT}s — forçando saída")
        if agent.waiting_list and agent.waiting_list[0] == vid:
            agent.waiting_list.pop(0)
        agent.vehicle_subscribers.pop(vid, None)
        agent.current_authorized_vehicle = None
        agent.authorization_timestamp    = None

    # ================= STATES =================

    class RedState(State):
        async def run(self):
            self.agent.current_color = "RED"
            print(f"[{self.agent.name}] 🔴 RED | Fila={len(self.agent.waiting_list)}")

            # Aguarda GRANT do Intermediário
            while not self.agent.force_green:
                await asyncio.sleep(0.5)
                self.agent.wait_bonus += 0.5

            self.agent.force_green = False
            self.set_next_state("TRANSITION")

    class TransitionState(State):
        async def run(self):
            self.agent.current_color = "RED"   # tratado como vermelho
            print(f"[{self.agent.name}] ⚠️ ALL RED")
            await asyncio.sleep(config.TRANSITION_TIME)
            self.set_next_state("GREEN")

    class GreenState(State):
        async def run(self):
            self.agent.current_color  = "GREEN"
            self.agent.passed_green_cars  = 0
            self.agent.passed_green_buses = 0

            initial_pressure = self.agent.queue_pressure()
            print(f"[{self.agent.name}] 🟢 GREEN | "
                  f"Fila: {len(self.agent.waiting_list)} veículo(s) "
                  f"(pressão {initial_pressure})")

            # Propagar onda verde ao semáforo seguinte
            forward_light = self.agent.get_forward_light()
            if initial_pressure > 0 and forward_light:
                msg = Message(to=forward_light)
                msg.set_metadata("performative", "inform")
                msg.body = json.dumps({"type": "flow", "value": initial_pressure})
                await self.send(msg)
                print(f"[{self.agent.name}] 📡 onda verde → {forward_light}")

            # ── Escoamento assíncrono: um veículo de cada vez ─────────────────
            # A cada tick de 0.5 s:
            #   • Se nenhum veículo está autorizado e a fila não está vazia,
            #     envia GRANT_PASS ao primeiro.
            #   • Se há um veículo autorizado, verifica se ultrapassou o timeout.
            #   • O DENY do Intermediário ativa force_red e sai do loop.
            while not self.agent.force_red:
                if self.agent.current_authorized_vehicle is None:
                    if self.agent.waiting_list:
                        await TrafficLightAgent._drain_one(self, "GREEN")
                else:
                    TrafficLightAgent._check_timeout(self.agent)
                await asyncio.sleep(0.5)

            self.agent.force_red      = False
            self.agent.wait_bonus     = 0
            self.agent.priority_weight = 0

            fila_pressao = self.agent.queue_pressure()
            print(f"🚦 [{self.agent.name}] Fim do Verde: "
                  f"Passaram {self.agent.passed_green_cars} carro(s) "
                  f"e {self.agent.passed_green_buses} autocarro(s). "
                  f"Pressão restante: {fila_pressao}.")
            self.set_next_state("YELLOW")

    class YellowState(State):
        async def run(self):
            self.agent.current_color      = "YELLOW"
            self.agent.passed_yellow_cars  = 0
            self.agent.passed_yellow_buses = 0
            print(f"[{self.agent.name}] 🟡 YELLOW")

            # O período amarelo tem duração fixa; usamos um deadline absoluto
            # para não acumular desvios com os asyncio.sleep encadeados.
            deadline = time.time() + config.YELLOW_TIME

            # ── Escoamento assíncrono durante o período amarelo ───────────────
            # Herda o veículo eventualmente autorizado no fim do Verde:
            # se ele ainda não confirmou, continua a aguardar (ou faz timeout).
            while time.time() < deadline:
                if self.agent.current_authorized_vehicle is None:
                    if self.agent.waiting_list:
                        await TrafficLightAgent._drain_one(self, "YELLOW")
                else:
                    TrafficLightAgent._check_timeout(self.agent)
                await asyncio.sleep(0.5)

            # ── Força a saída do veículo pendente no fim do Amarelo ───────────
            # Garante que nenhum GRANT_PASS fica em aberto ao entrar no Vermelho.
            if self.agent.current_authorized_vehicle is not None:
                vid = self.agent.current_authorized_vehicle
                print(f"[{self.agent.name}] ⏱️ Fim do Amarelo: {vid} ainda pendente — forçando saída")
                if self.agent.waiting_list and self.agent.waiting_list[0] == vid:
                    self.agent.waiting_list.pop(0)
                self.agent.vehicle_subscribers.pop(vid, None)
                self.agent.current_authorized_vehicle = None
                self.agent.authorization_timestamp    = None

            fila_pressao = self.agent.queue_pressure()
            print(f"🟡 [{self.agent.name}] Fim do Amarelo: "
                  f"Passaram {self.agent.passed_yellow_cars} carro(s) "
                  f"e {self.agent.passed_yellow_buses} autocarro(s). "
                  f"Pressão restante: {fila_pressao}.")
            self.set_next_state("RED")

    # ================= RECEÇÃO DE COMANDOS DO INTERMEDIÁRIO =================

    class ListenBehaviour(CyclicBehaviour):
        async def run(self):
            msg = await self.receive(timeout=2)
            if not msg:
                return

            data = json.loads(msg.body)

            if data["type"] == "grant":
                print(f"[{self.agent.name}] 💬 GRANT do Intermediário! 🟢 Avançando...")
                self.agent.force_green = True

            elif data["type"] == "deny":
                if self.agent.current_color == "GREEN":
                    print(f"[{self.agent.name}] 💬 DENY do Intermediário! 🔴 Fim do Verde...")
                    self.agent.force_red = True
                else:
                    print(f"[{self.agent.name}] 💬 DENY do Intermediário! 🔴 Aguardando...")
                    self.agent.wait_bonus += 5

            elif data["type"] == "flow":
                bonus = data["value"] * getattr(config, "WAVE_BONUS_MULTIPLIER", 2)
                self.agent.wait_bonus += bonus
                print(f"[{self.agent.name}] 📈 onda verde: +{bonus} pressão")

    # ================= CHEGADA DE VEÍCULOS =================
    # Protocolo: veículo envia performative="subscribe", body={"id":"CAR_123"}.
    # O veículo é SEMPRE enfileirado — a autorização para cruzar chega depois
    # via GRANT_PASS, enviado pelo GreenState ou YellowState.

    class VehicleSubscribeBehaviour(CyclicBehaviour):
        async def run(self):
            msg = await self.receive(timeout=2)
            if not msg:
                return

            try:
                data = json.loads(msg.body)
            except (json.JSONDecodeError, TypeError):
                return

            sim_id = data.get("id")
            if not sim_id:
                return

            sender_jid = str(msg.sender)
            is_bus     = sim_id.startswith("BUS_")

            # Registar e enfileirar — sempre, independentemente da fase atual
            self.agent.vehicle_subscribers[sim_id] = sender_jid
            self.agent.waiting_list.append(sim_id)

            queue_cars  = sum(1 for v in self.agent.waiting_list if not v.startswith("BUS_"))
            queue_buses = sum(1 for v in self.agent.waiting_list if v.startswith("BUS_"))

            reply = Message(to=sender_jid)
            reply.set_metadata("performative", "inform")
            reply.body = json.dumps({
                "event":         "SUBSCRIBED",
                "id":            sim_id,
                "current_color": self.agent.current_color,
                "queue_cars":    queue_cars,
                "queue_buses":   queue_buses,
            })
            await self.send(reply)
            print(f"[{self.agent.name}] 🔔 {sim_id} entrou na fila "
                  f"(carros:{queue_cars}, autocarros:{queue_buses}) — {self.agent.current_color}")

    # ================= CONFIRMAÇÃO DE PASSAGEM =================
    # Protocolo: veículo envia performative="unsubscribe", body={"id":"CAR_123"}
    # após atravessar fisicamente o cruzamento.
    # Apenas o veículo autorizado (current_authorized_vehicle) é processado;
    # confirmações tardias ou fora de ordem são descartadas.

    class VehicleUnsubscribeBehaviour(CyclicBehaviour):
        async def run(self):
            msg = await self.receive(timeout=2)
            if not msg:
                return

            try:
                data = json.loads(msg.body)
            except (json.JSONDecodeError, TypeError):
                return

            sim_id = data.get("id")
            if not sim_id:
                return

            # Descartar confirmações que não correspondem ao veículo autorizado
            # (ex: resposta tardia após timeout já ter forçado a saída)
            if sim_id != self.agent.current_authorized_vehicle:
                print(f"[{self.agent.name}] ⚠️ UNSUBSCRIBE de {sim_id} fora de ordem — ignorado")
                return

            # Remover da fila — por definição do protocolo está na posição 0
            if self.agent.waiting_list and self.agent.waiting_list[0] == sim_id:
                self.agent.waiting_list.pop(0)
            self.agent.vehicle_subscribers.pop(sim_id, None)

            # Contabilizar pela fase no momento da confirmação física
            is_bus = sim_id.startswith("BUS_")
            if self.agent.current_color == "GREEN":
                if is_bus: self.agent.passed_green_buses += 1
                else:      self.agent.passed_green_cars  += 1
            elif self.agent.current_color == "YELLOW":
                if is_bus: self.agent.passed_yellow_buses += 1
                else:      self.agent.passed_yellow_cars  += 1

            print(f"[{self.agent.name}] ✔️  {sim_id} confirmou passagem ({self.agent.current_color})")

            # Libertar slot — o loop de escoamento autorizará o próximo no tick seguinte
            self.agent.current_authorized_vehicle = None
            self.agent.authorization_timestamp    = None

    # ================= HEARTBEAT (Telemetria Contínua) =================

    class HeartbeatBehaviour(PeriodicBehaviour):
        async def run(self):
            if not self.agent.simulation_ready:
                return

            score = self.agent.calculate_score()

            msg = Message(to=self.agent.intermediary_jid)
            msg.set_metadata("performative", "inform")
            msg.body = json.dumps({
                "type":          "heartbeat",
                "score":         score,
                "direction":     self.agent.direction,
                "current_color": self.agent.current_color,
                "waiting":       self.agent.queue_pressure(),
            })
            await self.send(msg)

            # Telemetria silenciosa para o Regularizador (ponte para a UI)
            queue_cars  = sum(1 for v in self.agent.waiting_list if not v.startswith("BUS_"))
            queue_buses = sum(1 for v in self.agent.waiting_list if v.startswith("BUS_"))

            reg_msg = Message(to=f"semaforo_regularizador@{config.XMPP_DOMAIN}")
            reg_msg.set_metadata("performative", "inform")
            reg_msg.body = json.dumps({
                "jid":           str(self.agent.jid),
                "current_color": self.agent.current_color,
                "queue_cars":    queue_cars,
                "queue_buses":   queue_buses,
            })
            await self.send(reg_msg)

    # ================= RELATÓRIOS (Dashboard) =================

    class ReportBehaviour(PeriodicBehaviour):
        async def run(self):
            report = {
                "type":              "traffic_report",
                "waiting_pressure":  self.agent.queue_pressure(),
                "waiting_count":     len(self.agent.waiting_list),
                "wait_bonus":        self.agent.wait_bonus,
                "passed_green_cars":   self.agent.passed_green_cars,
                "passed_green_buses":  self.agent.passed_green_buses,
                "passed_yellow_cars":  self.agent.passed_yellow_cars,
                "passed_yellow_buses": self.agent.passed_yellow_buses,
                "passed_red":          self.agent.passed_red,
            }
            msg = Message(to=self.agent.intermediary_jid)
            msg.set_metadata("performative", "inform")
            msg.body = json.dumps(report)
            await self.send(msg)
