"""Gridwright ETL: read utility network data, check it, and load it into Gridwright.

The parts, in the order a run uses them:

``sources``    one adapter per kind of source file (extract and transform)
``pipeline``   runs an adapter and the steps every source shares
``check``      consistency, coverage (what studies and 3D will find) and the rule book
``load``       writes the result to a ``.nahb`` file or the database
"""

__version__ = "0.1.0"
