"""True multi-pass thermal-hydraulic network model, end-plate effect, and Bassiouny-Martin maldistribution.

Clean-room implementation strictly grounded in published open literature:
- Multi-pass plate-stack pass-pairing & mixed counter/co-current network coupling:
  Kandlikar & Shah (1989), ASME J. Heat Transfer 111(2), 300-313;
  Shah & Sekulic (2003), Fundamentals of Heat Exchanger Design, Ch. 3 & 7.
- Finite-plate end-channel single-sided heat transfer correction:
  Shah & Focke (1988), Plate Heat Exchangers and Their Design Theory, Eq. (27).
- Analytical U-type & Z-type header flow maldistribution and thermal penalty:
  Bassiouny & Martin (1984), Chem. Eng. Sci. 39(4), 693-710;
  Rao, Kumar & Das (2002), Int. J. Heat Mass Transfer 45, 3321-3331.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass
class PassBlock:
    """One contiguous thermal coupling block between hot pass ``p_hot`` and cold pass ``p_cold``."""

    hot_pass: int               # 0-indexed hot pass
    cold_pass: int              # 0-indexed cold pass
    n_plates: int               # Number of thermal plates shared between these two passes
    hot_dir: int                # +1 (top->bottom) or -1 (bottom->top)
    cold_dir: int               # +1 (top->bottom) or -1 (bottom->top)

    @property
    def is_counterflow(self) -> bool:
        return self.hot_dir != self.cold_dir

    @property
    def area_fraction(self) -> float:
        return float(self.n_plates)


@dataclass
class MultiPassTopology:
    """Exact pass-to-pass plate connectivity for arbitrary (N_pass_h / N_pass_c) PHEs."""

    n_pass_hot: int
    n_pass_cold: int
    arrangement: str
    ch_hot_per_pass: list[int]
    ch_cold_per_pass: list[int]
    blocks: list[PassBlock] = field(default_factory=list)
    counterflow_area_pct: float = 100.0
    parallel_area_pct: float = 0.0


def build_multipass_topology(
    n_channels_hot: int,
    n_channels_cold: int,
    n_pass_hot: int,
    n_pass_cold: int,
    arrangement: str = "counter",
    ch_hot_list: list[int] | None = None,
    ch_cold_list: list[int] | None = None,
    hot_pass_signs: list[float] | None = None,
    cold_pass_signs: list[float] | None = None,
) -> MultiPassTopology:
    """Trace every thermal plate in the stack to map exact hot-pass vs cold-pass pairing.

    In a plate pack of ``n_ch_h`` hot channels and ``n_ch_c`` cold channels arranged alternately
    (H0, C0, H1, C1, ...), thermal plate ``k`` separates hot channel ``k // 2`` and cold channel
    ``(k - 1) // 2`` (or ``k // 2``). Tracing every plate gives the exact counter-flow vs
    co-current area split for any symmetric (1/1, 2/2, 3/3) or asymmetric (2/1, 3/2, 4/2) pass layout.
    """
    n_ch_h_eff = max(1, int(n_channels_hot))
    n_ch_c_eff = max(1, int(n_channels_cold))
    nh_p = max(1, min(int(n_pass_hot), n_ch_h_eff))
    nc_p = max(1, min(int(n_pass_cold), n_ch_c_eff))
    is_par = (arrangement == "parallel")

    def _split(total: int, npass: int) -> list[int]:
        eff_n = max(1, min(npass, max(1, total)))
        base = max(1, total) // eff_n
        rem = max(1, total) - base * eff_n
        return [base + (1 if i < rem else 0) for i in range(eff_n)]

    ch_h = list(ch_hot_list)[:nh_p] if (ch_hot_list and len(ch_hot_list) == nh_p and sum(ch_hot_list) == n_ch_h_eff) else _split(n_ch_h_eff, nh_p)
    ch_c = list(ch_cold_list)[:nc_p] if (ch_cold_list and len(ch_cold_list) == nc_p and sum(ch_cold_list) == n_ch_c_eff) else _split(n_ch_c_eff, nc_p)

    # Map each individual hot/cold channel index to its pass index
    h_pass_of: list[int] = []
    for p_idx, cnt in enumerate(ch_h):
        h_pass_of.extend([p_idx] * max(1, cnt))

    # For counter-flow, cold pass 0 enters at the far end of the pack (highest hot pass index)
    c_pass_of: list[int] = []
    if is_par:
        for q_idx, cnt in enumerate(ch_c):
            c_pass_of.extend([q_idx] * max(1, cnt))
    else:
        for q_idx in range(nc_p - 1, -1, -1):
            c_pass_of.extend([q_idx] * max(1, ch_c[q_idx]))

    # Flow direction (+1 = top->bottom, -1 = bottom->top) in each pass.
    # Convert canonical vertical signs (+1 = upward, -1 = downward) via -sign when provided (P1-2).
    if hot_pass_signs is not None and len(hot_pass_signs) >= nh_p:
        h_dir = [-1 if s > 0 else 1 for s in hot_pass_signs[:nh_p]]
    else:
        h_dir = [1 if (p % 2 == 0) else -1 for p in range(nh_p)]

    if cold_pass_signs is not None and len(cold_pass_signs) >= nc_p:
        c_dir = [-1 if s > 0 else 1 for s in cold_pass_signs[:nc_p]]
    elif is_par:
        c_dir = [1 if (q % 2 == 0) else -1 for q in range(nc_p)]
    else:
        c_dir = [(-1 if ((nc_p - 1 - q) % 2 == 0) else 1) for q in range(nc_p)]

    # Build alternating sequence of channels: H0, C0, H1, C1, ...
    seq: list[tuple[str, int]] = []
    n_h_tot = len(h_pass_of)
    n_c_tot = len(c_pass_of)
    i_h = i_c = 0
    turn_h = n_h_tot >= n_c_tot
    while i_h < n_h_tot or i_c < n_c_tot:
        if turn_h and i_h < n_h_tot:
            seq.append(("H", h_pass_of[i_h]))
            i_h += 1
        elif i_c < n_c_tot:
            seq.append(("C", c_pass_of[i_c]))
            i_c += 1
        elif i_h < n_h_tot:
            seq.append(("H", h_pass_of[i_h]))
            i_h += 1
        turn_h = not turn_h

    # Count thermal plates separating adjacent (H, C) channel pairs
    pair_counts: dict[tuple[int, int], int] = {}
    for idx in range(len(seq) - 1):
        s1, p1 = seq[idx]
        s2, p2 = seq[idx + 1]
        if s1 == s2:
            continue
        hp = p1 if s1 == "H" else p2
        cp = p2 if s1 == "H" else p1
        pair_counts[(hp, cp)] = pair_counts.get((hp, cp), 0) + 1

    blocks: list[PassBlock] = []
    n_cf = 0
    n_pf = 0
    for (hp, cp), cnt in sorted(pair_counts.items()):
        blk = PassBlock(
            hot_pass=hp,
            cold_pass=cp,
            n_plates=cnt,
            hot_dir=h_dir[hp],
            cold_dir=c_dir[cp],
        )
        blocks.append(blk)
        if blk.is_counterflow:
            n_cf += cnt
        else:
            n_pf += cnt

    tot_p = max(1, n_cf + n_pf)
    return MultiPassTopology(
        n_pass_hot=nh_p,
        n_pass_cold=nc_p,
        arrangement=arrangement,
        ch_hot_per_pass=ch_h,
        ch_cold_per_pass=ch_c,
        blocks=blocks,
        counterflow_area_pct=100.0 * n_cf / tot_p,
        parallel_area_pct=100.0 * n_pf / tot_p,
    )


def _cell_effectiveness(ntu: float, cr: float, is_counter: bool) -> float:
    """Analytical effectiveness epsilon(NTU, Cr) for a single pure counter-flow or parallel-flow block."""
    ntu = max(0.0, float(ntu))
    cr = max(0.0, min(1.0, float(cr)))
    if ntu < 1e-9:
        return 0.0
    if not is_counter:
        return (1.0 - math.exp(-ntu * (1.0 + cr))) / (1.0 + cr)
    if abs(1.0 - cr) < 1e-4:
        return ntu / (1.0 + ntu)
    e = math.exp(-ntu * (1.0 - cr))
    return (1.0 - e) / max(1.0 - cr * e, 1e-9)


@dataclass
class MultiPassNetworkResult:
    """Detailed convergence and thermal-effectiveness result of multi-pass network solver."""

    F_mp: float
    T_hot_nodes: list[float]
    T_cold_nodes: list[float]
    eps_net: float
    converged: bool
    iterations: int
    max_node_diff: float
    q_imbalance_rel: float
    network_converged: bool = True
    equiv_inversion_ok: bool = True
    failure_reason: str = ""


def solve_multipass_network_detailed(
    topo: MultiPassTopology,
    UA_total: float,
    C_hot: float,
    C_cold: float,
    max_iter: int = 300,
    tol: float = 1e-6,
    *, block_ua: list[float] | None = None,
) -> MultiPassNetworkResult:
    """Solve coupled multi-pass capacity-rate network and invert exact LMTD/NTU factor F_mp.

    For 1/1 layouts, returns ``F_mp = 1.0`` directly. For multi-pass layouts (2/2, 2/1, 3/2,
    4/2, etc.), solves the iterative pass-by-pass effectiveness-NTU network across all
    ``PassBlock`` elements and inverts ``F_mp = NTU_eq / NTU_tot`` against the actual reference
    1D flow arrangement (counter-flow or parallel-flow) WITHOUT any artificial empirical floor.
    """
    if block_ua is not None:
        if len(block_ua) != len(topo.blocks) or any(not math.isfinite(v) or v < 0 for v in block_ua):
            raise ValueError("相邻板换热块 UA 必须逐块给定且为非负有限值")
        UA_total = math.fsum(block_ua)
    nh = topo.n_pass_hot
    nc = topo.n_pass_cold
    Ch = max(float(C_hot), 1e-3)
    Cc = max(float(C_cold), 1e-3)
    C_min = min(Ch, Cc)
    C_max = max(Ch, Cc)
    Cr_tot = C_min / C_max
    NTU_tot = max(1e-6, float(UA_total) / C_min)

    if (nh == 1 and nc == 1) or not topo.blocks:
        eps = _cell_effectiveness(max(0.0, UA_total) / C_min, Cr_tot, topo.arrangement != "parallel")
        ok_trivial = (nh == 1 and nc == 1)
        return MultiPassNetworkResult(
            F_mp=1.0,
            T_hot_nodes=[1.0, 1.0 - eps * C_min / Ch],
            T_cold_nodes=[0.0, eps * C_min / Cc],
            eps_net=eps,
            converged=ok_trivial,
            iterations=0,
            max_node_diff=0.0,
            q_imbalance_rel=0.0,
            network_converged=ok_trivial,
            equiv_inversion_ok=ok_trivial,
            failure_reason="" if ok_trivial else "多流程拓扑无有效板片传热块",
        )

    tot_plates = sum(b.n_plates for b in topo.blocks)
    if tot_plates <= 0:
        return MultiPassNetworkResult(
            F_mp=1.0,
            T_hot_nodes=[1.0, 0.0],
            T_cold_nodes=[0.0, 1.0],
            eps_net=0.0,
            converged=True,
            iterations=0,
            max_node_diff=0.0,
            q_imbalance_rel=0.0,
            network_converged=True,
            equiv_inversion_ok=True,
            failure_reason="",
        )

    # Pre-group blocks per hot pass and cold pass to compute parallel flow splits
    h_plates = [0] * nh
    c_plates = [0] * nc
    for b in topo.blocks:
        h_plates[b.hot_pass] += b.n_plates
        c_plates[b.cold_pass] += b.n_plates

    # Normalized inlet temperatures: Th_in = 1.0, Tc_in = 0.0
    if Ch >= 1e3 * Cc:
        Th_node = [1.0] * (nh + 1)
    else:
        Th_node = [1.0 - i / nh for i in range(nh + 1)]
    if Cc >= 1e3 * Ch:
        Tc_node = [0.0] * (nc + 1)
    else:
        Tc_node = [j / nc for j in range(nc + 1)]
    Th_node[0] = 1.0
    Tc_node[0] = 0.0

    # Iterative Gauss-Seidel relaxation across all pass-to-pass blocks
    max_diff = 0.0
    iters = 0
    net_converged = False
    for it in range(1, max(1, int(max_iter)) + 1):
        iters = it
        h_out_num = [0.0] * nh
        h_out_den = [0.0] * nh
        c_out_num = [0.0] * nc
        c_out_den = [0.0] * nc

        for index, b in enumerate(topo.blocks):
            frac_ua = b.n_plates / tot_plates
            UA_b = UA_total * frac_ua if block_ua is None else block_ua[index]
            Ch_b = Ch * (b.n_plates / max(h_plates[b.hot_pass], 1))
            Cc_b = Cc * (b.n_plates / max(c_plates[b.cold_pass], 1))
            Cmin_b = min(Ch_b, Cc_b)
            Cmax_b = max(Ch_b, Cc_b)
            Cr_b = Cmin_b / max(Cmax_b, 1e-9)
            NTU_b = UA_b / max(Cmin_b, 1e-9)
            eps_b = _cell_effectiveness(NTU_b, Cr_b, b.is_counterflow)

            Th_in_b = Th_node[b.hot_pass]
            Tc_in_b = Tc_node[b.cold_pass]
            Q_b = eps_b * Cmin_b * (Th_in_b - Tc_in_b)
            Th_out_b = Th_in_b - Q_b / max(Ch_b, 1e-9)
            Tc_out_b = Tc_in_b + Q_b / max(Cc_b, 1e-9)

            h_out_num[b.hot_pass] += Ch_b * Th_out_b
            h_out_den[b.hot_pass] += Ch_b
            c_out_num[b.cold_pass] += Cc_b * Tc_out_b
            c_out_den[b.cold_pass] += Cc_b

        max_diff = 0.0
        for p in range(nh):
            new_t = h_out_num[p] / max(h_out_den[p], 1e-9)
            new_t = 0.65 * new_t + 0.35 * Th_node[p + 1]
            max_diff = max(max_diff, abs(new_t - Th_node[p + 1]))
            Th_node[p + 1] = new_t
        for q in range(nc):
            new_t = c_out_num[q] / max(c_out_den[q], 1e-9)
            new_t = 0.65 * new_t + 0.35 * Tc_node[q + 1]
            max_diff = max(max_diff, abs(new_t - Tc_node[q + 1]))
            Tc_node[q + 1] = new_t

        q_h_it = Ch * (1.0 - Th_node[-1])
        q_c_it = Cc * (Tc_node[-1] - 0.0)
        q_mid_it = 0.5 * (abs(q_h_it) + abs(q_c_it))
        q_imb_it = abs(q_h_it - q_c_it) / max(q_mid_it, 1e-9)
        if max_diff < tol and q_imb_it < 1e-5:
            net_converged = True
            break

    # Overall effectiveness and energy balance achieved by the multi-pass network
    Q_h_net = Ch * (1.0 - Th_node[-1])
    Q_c_net = Cc * (Tc_node[-1] - 0.0)
    Q_net = 0.5 * (Q_h_net + Q_c_net)
    q_imbalance_rel = abs(Q_h_net - Q_c_net) / max(abs(Q_net), 1e-9)
    eps_net = max(1e-8, min(0.999999, Q_net / max(C_min, 1e-9)))

    node_converged = net_converged and (q_imbalance_rel < 1e-3)
    equiv_inversion_ok = True
    failure_reason = ""
    if not node_converged:
        failure_reason = (
            f"多流程节点能量平衡未完全收敛（迭代 {iters} 次，最大节点差 {max_diff:.2e}，"
            f"热平衡偏差 {q_imbalance_rel:.2e}）"
        )

    is_ref_counter = (topo.arrangement != "parallel")
    if is_ref_counter:
        eps_cf = _cell_effectiveness(NTU_tot, Cr_tot, is_counter=True)
        if eps_net >= eps_cf * 0.99999:
            F_mp = 1.0
        else:
            # Invert pure counter-flow epsilon(NTU_eq, Cr) = eps_net -> F_mp = NTU_eq / NTU_tot
            if abs(1.0 - Cr_tot) < 1e-4:
                ntu_eq = eps_net / max(1.0 - eps_net, 1e-9)
            else:
                ratio = (1.0 - eps_net * Cr_tot) / max(1.0 - eps_net, 1e-9)
                ntu_eq = math.log(max(ratio, 1.0 + 1e-12)) / (1.0 - Cr_tot)
            F_mp = max(1e-4, min(1.0, ntu_eq / max(NTU_tot, 1e-9)))
    else:
        # Parallel-flow reference: eps_par(NTU_eq, Cr) = (1 - exp(-NTU_eq*(1+Cr))) / (1+Cr)
        eps_par_lim = 1.0 / (1.0 + Cr_tot)
        if eps_net >= eps_par_lim:
            # Multi-pass network outperforms pure parallel-flow thermodynamic asymptote.
            # Keep network_converged separate from 1-D equivalent parallel inversion availability (F05),
            # and keep overall converged=False so sizing continues to reject unsupported parallel multi-pass regimes.
            F_mp = 1.0
            equiv_inversion_ok = False
            if node_converged:
                failure_reason = (
                    f"多流程网络节点已收敛（ε_net={eps_net:.4f}），但超出单程并流理论上限 "
                    f"ε_par_max={eps_par_lim:.4f}，当前 1-D 等效单程并流反演无法表示该高 NTU 多流程布置，"
                    f"已拒绝用于选型（建议改用逆流或减少串联流程）"
                )
        else:
            ntu_eq = -math.log(max(1.0 - eps_net * (1.0 + Cr_tot), 1e-9)) / (1.0 + Cr_tot)
            F_mp = ntu_eq / NTU_tot

    return MultiPassNetworkResult(
        F_mp=F_mp,
        T_hot_nodes=Th_node,
        T_cold_nodes=Tc_node,
        eps_net=eps_net,
        converged=node_converged and equiv_inversion_ok,
        iterations=iters,
        max_node_diff=max_diff,
        q_imbalance_rel=q_imbalance_rel,
        network_converged=node_converged,
        equiv_inversion_ok=equiv_inversion_ok,
        failure_reason=failure_reason,
    )


def solve_multipass_network_F(
    topo: MultiPassTopology,
    UA_total: float,
    C_hot: float,
    C_cold: float,
    max_iter: int = 300,
    tol: float = 1e-6,
) -> tuple[float, list[float], list[float]]:
    """Solve coupled multi-pass capacity-rate network to obtain exact NTU/LMTD factor F_mp."""
    res = solve_multipass_network_detailed(topo, UA_total, C_hot, C_cold, max_iter=max_iter, tol=tol)
    return res.F_mp, res.T_hot_nodes, res.T_cold_nodes


def end_plate_correction_factor(n_thermal_plates: int, ntu_est: float = 1.5) -> float:
    """Finite-plate end-channel correction factor (Shah & Focke 1988).

    The two outermost channels exchange heat on only one side (against one thermal plate and one
    adiabatic frame/cover plate). Negligible for large packs (N_e > 50, factor > 0.99), but
    reduces effective heat transfer by ~3-7% for compact packs (N_e = 8..20).
    """
    ne = max(2, int(n_thermal_plates))
    if ne >= 80:
        return 1.0
    ntu = max(0.2, min(6.0, float(ntu_est)))
    # Empirical engineering approximation matching Shah & Focke (1988) Fig. 9 (0.85/(ne+1) fit)
    loss = (0.85 / (ne + 1.0)) * (ntu / (1.0 + 0.5 * ntu))
    return max(0.86, min(1.0, 1.0 - loss))


@dataclass
class MaldistributionAnalysis:
    """Bassiouny & Martin (1984) channel flow distribution & thermal effectiveness penalty."""

    m2: float                           # Maldistribution parameter m^2
    flow_ratio_max_min: float           # w_max / w_min across channels in a pass
    flow_cv_pct: float                  # Coefficient of variation of channel flow (%)
    thermal_factor: float               # Effective thermal factor eta_maldist in [0.80, 1.00]
    thermal_penalty_pct: float          # (1 - thermal_factor) * 100 (%)
    channel_flows_norm: list[float] = field(default_factory=list)


def analyze_bassiouny_martin_maldistribution(
    n_ch_per_pass: float,
    A_ch_m2: float,
    A_port_m2: float,
    dp_channel_Pa: float,
    G_ch: float,
    rho_mean: float,
    nozzle_layout: str = "U",
    ntu_side: float = 1.5,
    nu_re_exp: float = 0.65,
) -> MaldistributionAnalysis:
    """Compute engineering Bassiouny & Martin (1984) channel flow distribution and thermal penalty.

    Uses a 1D manifold-momentum approximation (m² scaled by 0.85 for Z-type headers):
    - U-type header (inlet & outlet same end): w(z) proportional to cosh(m*(1 - z))
      (highest flow near inlet ports, lowest at dead end).
    - Z-type header (opposite ends): opposing static pressure recovery yields a U-shaped
      profile peaking near both ends with lower overall spread for moderate m^2.
    """
    k_ch = max(2, int(round(n_ch_per_pass)))
    dyn_ch = max((G_ch * G_ch) / (2.0 * max(rho_mean, 0.1)), 1.0)
    zeta_ch = max(dp_channel_Pa / dyn_ch, 1.0)
    area_ratio = (max(n_ch_per_pass, 1.0) * max(A_ch_m2, 1e-7)) / max(A_port_m2, 1e-6)
    m2_raw = (area_ratio * area_ratio) / zeta_ch
    is_z = (nozzle_layout or "U").upper() == "Z"
    m2 = m2_raw * (0.85 if is_z else 1.0)
    m = math.sqrt(max(0.0, min(m2, 25.0)))

    # Sample normalized flow w_i across discrete channel positions xi_i in (0, 1)
    n_sample = min(k_ch, 40)
    ws_raw: list[float] = []
    for i in range(n_sample):
        xi = (i + 0.5) / n_sample
        if m < 1e-4:
            ws_raw.append(1.0)
        elif is_z:
            # Z-type: symmetric dip in middle, elevated at inlet/outlet ends
            ws_raw.append(math.cosh(m * (xi - 0.5)))
        else:
            # U-type: monotonically decaying from inlet (xi=0) to dead end (xi=1)
            ws_raw.append(math.cosh(m * (1.0 - xi)))

    mean_w = sum(ws_raw) / max(len(ws_raw), 1)
    ws = [w / max(mean_w, 1e-9) for w in ws_raw]
    w_min = max(min(ws), 1e-3)
    w_max = max(ws)
    ratio = min(6.0, w_max / w_min)
    var = sum((w - 1.0) ** 2 for w in ws) / max(len(ws), 1)
    cv_pct = 100.0 * math.sqrt(var)

    # Parallel-channel NTU thermal effectiveness degradation (Rao et al. 2002):
    # Each channel has local NTU_k = NTU_0 * w_k^(nu_re_exp - 1) and capacity rate ~ w_k
    ntu0 = max(0.25, min(6.0, float(ntu_side)))
    eps_uniform = 1.0 - math.exp(-ntu0)
    eps_actual = sum(
        w * (1.0 - math.exp(-ntu0 * (max(w, 0.05) ** (nu_re_exp - 1.0))))
        for w in ws
    ) / max(len(ws), 1)
    eta = max(0.80, min(1.0, eps_actual / max(eps_uniform, 1e-6)))
    # Only engage noticeable thermal penalty when maldistribution is non-trivial (m^2 > 0.05)
    if m2 < 0.05:
        eta = 1.0
    penalty_pct = max(0.0, (1.0 - eta) * 100.0)

    return MaldistributionAnalysis(
        m2=m2,
        flow_ratio_max_min=ratio,
        flow_cv_pct=cv_pct,
        thermal_factor=eta,
        thermal_penalty_pct=penalty_pct,
        channel_flows_norm=ws,
    )
