# shellcheck shell=sh
# NuOrb-Server (v0.7.8, Review Runde 2, A1-8): ersetzt Hermes' /etc/profile.d/hermes.sh. Debians /etc/profile setzt
# PATH in Login-Shells neu (bash -l, Terminal-Werkzeug „bash -lic“); Hermes stellt dann seine Ordner VOR die
# Systempfade, darunter /opt/data/.local/bin (gehört hermes). Hier: NuOrbs Wrapper und Hermes' Programme vorn wie im
# ENV PATH des Images, /opt/data/.local/bin nur ganz hinten (findet, was es nur dort gibt, überschattet nichts).
for __hermes_p in /opt/hermes/.venv/bin /opt/hermes/bin /opt/nuorb/guard; do
    case ":$PATH:" in
        *":$__hermes_p:"*) ;;
        *) PATH="$__hermes_p:$PATH" ;;
    esac
done
case ":$PATH:" in
    *":/opt/data/.local/bin:"*) ;;
    *) PATH="$PATH:/opt/data/.local/bin" ;;
esac
unset __hermes_p
export PATH
