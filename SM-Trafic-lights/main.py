import asyncio
from collections import deque
from intermediary_agent import IntermediaryAgent
from regularizer_agent import RegularizerAgent
import config


# ─── Parser ────────────────────────────────────────────────────────────────────

def parse_map(matrix):
    """
    Devolve intersection_configs: lista de dicts, um por cruzamento.
    Cada dict: { 'id', 'semaphores': [{ 'jid', 'position', 'direction',
                                         'group', 'next_light' }] }
    """
    rows = len(matrix)
    cols = len(matrix[0]) if rows else 0
    domain = config.XMPP_DOMAIN

    def in_bounds(r, c):
        return 0 <= r < rows and 0 <= c < cols

    # ── Agrupar células de cruzamento em clusters (BFS) ────────────────────
    visited_cross = set()
    intersections = []      # lista de frozensets com as posições do cluster
    cell_to_cluster = {}    # (r,c) → índice do cluster

    for r in range(rows):
        for c in range(cols):
            if matrix[r][c] in config.CROSSING_SYMBOLS and (r, c) not in visited_cross:
                cluster = set()
                q = deque([(r, c)])
                while q:
                    cr, cc = q.popleft()
                    if (cr, cc) in visited_cross:
                        continue
                    if matrix[cr][cc] not in config.CROSSING_SYMBOLS:
                        continue
                    visited_cross.add((cr, cc))
                    cluster.add((cr, cc))
                    for dr, dc in ((-1,0),(1,0),(0,-1),(0,1)):
                        nr, nc = cr+dr, cc+dc
                        if in_bounds(nr, nc) and (nr, nc) not in visited_cross:
                            q.append((nr, nc))
                idx = len(intersections)
                intersections.append(frozenset(cluster))
                for cell in cluster:
                    cell_to_cluster[cell] = idx

    # ── Determinar a direção de cada semáforo ──────────────────────────────
    #
    # Varrimento vertical → aceitar apenas setas verticais (↑ ↓)
    # Varrimento horizontal → aceitar apenas setas horizontais (→ ←)
    # Paramos antes de cruzar outro 'S'.

    def get_direction(r, c):
        scan_order = [
            (-1, 0, config.VERTICAL_ARROWS),
            (+1, 0, config.VERTICAL_ARROWS),
            (0, +1, config.HORIZONTAL_ARROWS),
            (0, -1, config.HORIZONTAL_ARROWS),
        ]
        for dr, dc, valid in scan_order:
            nr, nc = r + dr, c + dc
            while in_bounds(nr, nc):
                cell = matrix[nr][nc]
                if cell in valid:
                    vec = config.ROAD_DIRECTION[cell]
                    return vec, config.DIRECTION_NAME[vec]
                if cell == 'S':
                    break   # não cruzar outro semáforo
                nr += dr
                nc += dc
        return None, 'UNKNOWN'

    # ── Encontrar o próximo semáforo na direção do tráfego (onda verde) ────

    def find_next_sem(r, c, dr, dc):
        nr, nc = r + dr, c + dc
        while in_bounds(nr, nc):
            if matrix[nr][nc] == 'S':
                return (nr, nc)
            nr += dr
            nc += dc
        return None

    # ── Encontrar o cruzamento que este semáforo alimenta (entrada) ────────
    #
    # O 'S' é atribuído ao cruzamento que vai ENTRAR (à sua frente na direção
    # do tráfego), não ao que acabou de sair.

    def find_entry_cluster(r, c, dr, dc):
        nr, nc = r + dr, c + dc
        while in_bounds(nr, nc):
            pos = (nr, nc)
            if pos in cell_to_cluster:
                return cell_to_cluster[pos]
            if matrix[nr][nc] == 'S':
                break   # não atravessar outro semáforo
            nr += dr
            nc += dc
        return None

    # ── Construir configs por cruzamento ───────────────────────────────────

    inter_to_sems = {i: [] for i in range(len(intersections))}

    for r in range(rows):
        for c in range(cols):
            if matrix[r][c] != 'S':
                continue

            vec, dir_name = get_direction(r, c)

            # ── Overrides manuais para semáforos cujo contexto visual é ambíguo ──
            # (25,3): rodeado por '╠','╩','P','S' sem setas adjacentes claras;
            #          controla a entrada no cruzamento à sua esquerda → WEST.
            # ── Overrides manuais para semáforos cujo contexto visual é ambíguo ──
            if vec is None:
                if r == 25 and c == 3:
                    dir_name = "WEST"
                    vec = (0, -1)  # A direção WEST é sempre linha 0, coluna -1
                    print(f"[PARSER] 🔧 Override manual aplicado: semáforo em ({r},{c}) → {dir_name}")
                else:
                    print(f"[PARSER] ⚠️  Semáforo em ({r},{c}) sem direção detetada – ignorado")
                    continue

            next_pos  = find_next_sem(r, c, *vec)
            entry_idx = find_entry_cluster(r, c, *vec)

            # Grupo dentro do cruzamento:
            #   A = tráfego horizontal (EAST / WEST)
            #   B = tráfego vertical   (NORTH / SOUTH)
            group = 'A' if dir_name in ('EAST', 'WEST') else 'B'

            sem_jid  = f"semaforo{r}x{c}@{domain}"
            next_jid = (f"semaforo{next_pos[0]}x{next_pos[1]}@{domain}"
                        if next_pos else None)

            sem_cfg = {
                'jid':       sem_jid,
                'position':  (r, c),
                'direction': dir_name,
                'group':     group,
                'next_light': next_jid,
            }

            if entry_idx is not None:
                inter_to_sems[entry_idx].append(sem_cfg)
            else:
                print(f"[PARSER] ⚠️  Semáforo em ({r},{c}) dir={dir_name} – cruzamento não encontrado à frente, ignorado")

    # ── Montar lista final (só cruzamentos com semáforos) ─────────────────

    intersection_configs = []
    for idx in range(len(intersections)):
        sems = inter_to_sems[idx]
        if sems:
            intersection_configs.append({
                'id':        idx,
                'semaphores': sems,
            })

    return intersection_configs


# ─── Main ──────────────────────────────────────────────────────────────────────

async def main():
    intersection_configs = parse_map(config.MATRIZ_MANUAL)

    print(f"\n[MAIN] Mapa analisado: {len(intersection_configs)} cruzamentos com semáforos\n")
    for inter in intersection_configs:
        sems = inter['semaphores']
        print(f"  Cruzamento {inter['id']:>2} → {len(sems)} semáforo(s): "
              + ", ".join(f"({s['position'][0]},{s['position'][1]}) {s['direction']}" for s in sems))
    print()

    # ── Regularizador (ponte para a UI) ──────────────────────────────────────────
    regularizer_jid = f"semaforo_regularizador@{config.XMPP_DOMAIN}"
    regularizer = RegularizerAgent(regularizer_jid, config.PASSWORD, verify_security=False)
    await regularizer.start(auto_register=True)
    print(f"[MAIN] 📡 Regularizador {regularizer_jid} iniciado")

    all_intermediaries = []

    for inter in intersection_configs:
        idx = inter['id']
        jid = f"intermediario{idx}@{config.XMPP_DOMAIN}"

        agent = IntermediaryAgent(jid, config.PASSWORD, verify_security=False)
        # Injetar a configuração dos semáforos ANTES de start()
        # → create_agents() irá consumi-la em vez de varrer config.MAP
        agent.semaphore_configs = inter['semaphores']

        await agent.start(auto_register=True)
        all_intermediaries.append(agent)
        print(f"[MAIN] 🧠 Intermediário {jid} iniciado ({len(inter['semaphores'])} semáforos)")

    # ── Sincronização de arranque ─────────────────────────────────────────────
    # Aguarda a estabilização das ligações XMPP antes de libertar o tráfego.
    print("[MAIN] ⏳ A aguardar estabilização da rede XMPP (2 s)...")
    await asyncio.sleep(2)

    # Dá o tiro de partida simultâneo a Intermediários e Semáforos.
    total_sems = 0
    for intermediary in all_intermediaries:
        intermediary.simulation_ready = True          # desbloqueia o Balancer
        for semaforo in intermediary.traffic_lights:
            semaforo.simulation_ready = True          # desbloqueia Sensor + Heartbeat
            total_sems += 1

    print(f"[MAIN] 🚀 Tiro de partida! {len(all_intermediaries)} intermediários + {total_sems} semáforos ativos. Ctrl+C para parar.\n")

    try:
        await asyncio.sleep(120)
    except asyncio.CancelledError:
        pass

    print("\n[MAIN] A parar agentes...")
    for agent in all_intermediaries:
        await agent.stop_all()
        await agent.stop()

    await regularizer.stop()
    print("🛑 Sistema terminado")


if __name__ == "__main__":
    asyncio.run(main())
