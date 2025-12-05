# viz_model.py
import matplotlib.pyplot as plt
import numpy as np

def plot_breakdown(breakdown, match_id):
    labels = ["synergy","pool_fit","meta","counter"]
    r_vals = [breakdown["synergy_r"], breakdown["pool_fit_r"], breakdown["meta_r"], breakdown["counter_r"]]
    d_vals = [breakdown["synergy_d"], breakdown["pool_fit_d"], breakdown["meta_d"], breakdown["counter_d"]]
    x = np.arange(len(labels))
    width = 0.35
    plt.figure(figsize=(8,4))
    plt.bar(x - width/2, r_vals, width, label="Radiant")
    plt.bar(x + width/2, d_vals, width, label="Dire")
    plt.xticks(x, labels)
    plt.ylabel("Component value")
    plt.title(f"Draft Score breakdown for match {match_id}")
    plt.legend()
    plt.tight_layout()
    plt.savefig(f"reports/match_{match_id}_breakdown.png")
    plt.close()