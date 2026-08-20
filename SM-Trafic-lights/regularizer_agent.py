import json
from spade.agent import Agent
from spade.behaviour import CyclicBehaviour, PeriodicBehaviour
from spade.message import Message
from spade.template import Template
import config


class RegularizerAgent(Agent):
# Inicialização do agente regularizador, responsável por agregar
    async def setup(self):
        print(f"[{self.name}] 📡 Regularizador iniciado — a agregar estado de {0} semáforos")
        self.map_state = {}

        template_inform = Template()
        template_inform.set_metadata("performative", "inform")
        self.add_behaviour(self.ListenBehaviour(), template_inform)
        self.add_behaviour(self.SendBehaviour(period=1))

    # Recebe o estado individual de cada semáforo e actualiza o dicionário central.
    class ListenBehaviour(CyclicBehaviour):
        async def run(self):
            msg = await self.receive(timeout=2)
            if not msg:
                return
            try:
                data = json.loads(msg.body)
            except (json.JSONDecodeError, TypeError):
                return

            jid = data.get("jid")
            if not jid:
                return
# Atualiza o estado global dos semáforos no mapa interno do agente
            self.agent.map_state[jid] = {
                "current_color": data.get("current_color"),
                "queue_cars":    data.get("queue_cars"),
                "queue_buses":   data.get("queue_buses"),
            }

    # Agrega todo o map_state num único JSON e envia-o para a UI a cada segundo.
    class SendBehaviour(PeriodicBehaviour):
        async def run(self):
            if not self.agent.map_state:
                return

            msg = Message(to=f"ui@{config.XMPP_DOMAIN}")
            msg.set_metadata("performative", "inform")
            msg.body = json.dumps(self.agent.map_state)
            await self.send(msg)
