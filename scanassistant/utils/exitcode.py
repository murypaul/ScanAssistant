"""Code de sortie du processus, mémorisé pour les sorties qui ne passent pas par l'interpréteur.

Le garde-fou de sortie des tâches longues (`gui.task_runner`) quitte par `os._exit` quand un fil
refuse de s'arrêter : l'interpréteur ne rend alors pas la main, et le code de sortie réel (celui
de `sys.exit(main())`, un code d'erreur d'une commande, une exception non rattrapée) serait perdu.
`run` l'enregistre avant que l'interpréteur ne le consomme.
"""

from __future__ import annotations

from collections.abc import Callable

_code = 0


def remember(code: object) -> int:
    """Mémorise le code de sortie et le renvoie : `None` vaut 0, un entier est gardé tel quel,
    tout autre objet (message de `sys.exit("...")`) vaut 1, comme pour l'interpréteur."""
    global _code
    _code = 0 if code is None else code if isinstance(code, int) else 1
    return _code


def current() -> int:
    return _code


def run(main: Callable[[], object]) -> int:
    """Exécute `main` et mémorise le code de sortie : sa valeur de retour, celui d'un
    `SystemExit` qui la traverse (relevé ensuite), 1 pour toute autre exception (relevée)."""
    try:
        code = main()
    except SystemExit as exc:
        remember(exc.code)
        raise
    except BaseException:
        remember(1)
        raise
    return remember(code)
