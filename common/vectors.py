import numpy as np


def unit_rows(vecs):
    #half precision leaves a vector up to 1.2e-4 off length 1, and /unique ties lines at 1e-6
    rows = np.asarray(vecs, dtype=np.float32)
    rows /= np.linalg.norm(rows, axis=1, keepdims=True)
    return rows
