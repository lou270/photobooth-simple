# CLAUDE.md

## Git
- Fusionner dans main par avance rapide (`git merge --ff-only`) quand la branche
  n'a qu'un ou deux commits ; sinon un commit de merge `--no-ff`.
- Ne jamais pousser sans qu'on le demande.

## Carte du code

De quoi s'orienter sans tout relire. L'arborescence commentée est dans
README.md (« Project layout »). Code, commentaires et commits sont en anglais.

### Démarrage : `photoboothapp.py`
- `PhotoboothApp.__init__` lit `config.ini` (`libs/config.py`), fixe la langue
  et les délais (`TIMINGS`), crée l'anneau LED et les chevrons.
- `on_start` enchaîne cinq étapes derrière `LoadingScreen` : `_open_devices`
  (`DeviceUtils`), `_load_templates`, `_open_storage` (`SessionStorage`,
  `StatsStore`, `RemoteStore`), `_start_services` (`UsbTransfer`, `WebServer`),
  `_build_screens` (`ScreenMgr`). Si une étape lève une exception, la borne
  affiche l'échec et redémarre quand on appuie sur OK.
- L'app sert de façade : écrans et serveur web passent par ses méthodes
  (`trigger_shot`, `trigger_collage`, `trigger_print`, `finalize_session`,
  `stage_remote_photo`, `request_restart`…), pas par les périphériques.

### Parcours d'une session : `libs/screens/`
START → SELECT_FORMAT (sauté s'il n'y a qu'un template) → COUNTDOWN →
CONFIRM_CAPTURE (→ COUNTDOWN pour la photo suivante ou à refaire) →
PROCESSING → REVIEW → PRINTING → START. À côté : ERROR, COPYING (export USB),
REMOTE_GALLERY (photo d'un téléphone → PROCESSING), SERVICE (écran de
l'opérateur : état de la borne, horloge, redémarrage, extinction).
- Noms dans `names.py` (`ScreenNames`), construction dans `manager.py`
  (`ScreenMgr`). Échap ramène à l'accueil ; Entrée et Espace appellent
  `on_keyboard_action()` de l'écran courant.
- Chaque écran a `on_entry(kwargs)` et `on_exit()`, appelés par
  `app.transition_to(nom, **kwargs)`.
- Bases dans `base.py` : `BackgroundScreen`, `ColorScreen` et
  `HomeTimeoutMixin` (retour à l'accueil, anneau sur le bouton maison).
- Widgets partagés dans `libs/kivywidgets.py`. Les marges se mesurent avec
  `short_side()`.
- Écran de service (`service.py`) : on y entre par `ServiceDoor`, depuis un
  appui long sur le coin haut droit de l'accueil (`LongPressCorner`) ou le
  bouton SERVICE d'une erreur qui attend un opérateur, après le code
  `SERVICE_PIN` s'il y en a un. Ses fenêtres sont dans `popups.py` : sur la
  base `CardPopup`, `PinPopup`, `ClockPopup`, `ChoicePopup` et `LogPopup` ;
  sur `Overlay`, plein écran, `PhotoTestPopup`.
- Onglet Réglages de l'écran de service : `service_settings.py` dessine
  (`BoothSettingsPanel`, pas `SettingsPanel` : Kivy a une règle de ce nom),
  `libs/booth_settings.py` (sans Kivy) dit quels champs du formulaire admin
  sont proposés, dans quel ordre, et comment un appui les fait avancer.
  L'enregistrement passe par `app.save_booth_settings`, puis
  `request_restart`, sauf si tout ce qui a changé est dans `LIVE` (exposition,
  niveaux et paires des chevrons, compte à rebours) : `app.apply_live_settings` le prend
  alors en compte à chaud. Le bouton Photo test essaie l'exposition affichée
  avant qu'elle soit enregistrée ; Annuler ou quitter l'écran remet celle de
  config.ini. Une nouvelle orientation est mise à l'essai
  (`libs/rotation_trial.py`) : la borne redémarrée demande de la garder.
- Sur l'écran d'échec de démarrage, SERVICE ouvre l'écran de service hors du
  `ScreenMgr` (`PhotoboothApp._open_service_from_failure`, `back` appelable).
  Ce qui n'a pas démarré manque alors : `app.devices`, le stockage, le serveur
  web. Tout ce que l'écran de service demande à l'application doit le
  supporter.
- Chaque ligne de l'écran de service porte les boutons que son état appelle
  (`ROW_ACTIONS` dans `service.py`, choisis par `Check.actions`). Un bouton
  passe par `ServiceScreen._act`, qui l'annonce sur la ligne puis dit comment
  il s'est terminé ; ce qui coûte quelque chose passe d'abord par `_confirm`.

### Threads
- Kivy ne se touche que depuis le thread principal. Ailleurs :
  `Clock.schedule_once`, ou `app.request_transition_to` pour changer d'écran.
- Prise de vue et collage : `ProcessRunner` (`libs/core/process_runner.py`),
  un travail suivi à la fois, que les écrans interrogent depuis leur horloge.
  Un travail bloqué dans la caméra est abandonné, puis les périphériques sont
  reconstruits (`reset_devices`).
- Écriture des sessions et photos des téléphones : `app.start_photo_task`,
  les tâches s'exécutent l'une après l'autre, car toutes travaillent dans `DCIM/tmp`.
- Serveur web, export USB et rechargement des templates ont leurs propres threads,
  tout comme la surveillance de la file CUPS (`_watch_printer`), qui relance une
  file que le pilote a mise en pause (plus de papier, capot ouvert).
- L'écran de service interroge `app.get_health_report()` dans un thread toutes
  les 5 s (CUPS et la caméra sont lents), et les commandes système
  (`app.set_system_clock`, `power_off_machine`, `reboot_machine`) rappellent
  l'écran sur le thread principal. Ses actions de dépannage
  (`app.retry_printer`, `clear_print_queue`, `print_test_page`,
  `reconnect_camera`, `test_lights`) passent par `_run_service_action` : hors
  du thread principal, puis `on_done(ok, valeur)` dessus. La photo test
  (`app.take_test_photo`) suit le `ProcessRunner`, sous le même délai qu'une
  prise de vue, et reconstruit les périphériques si elle échoue.

### Où vit quoi
- Caméras : contrat dans `libs/hardware/camera.py`, backends Picamera2,
  gPhoto2 (via `libs/gphoto2.py`) et OpenCV dans `libs/device_utils.py`,
  `FakeCamera` dans `libs/hardware/fake.py` (`CAMERA = fake`). `DeviceUtils`
  regroupe la caméra et l'imprimante CUPS.
- Lumières : `libs/hardware/led.py` (anneau WS2812) et `chevrons.py` (PWM par
  GPIO, ou par un RP2040 avec `firmware/chevrons_rp2040/main.py`). Désactivées
  ou absentes, elles ne font rien.
- Fichiers : `SessionStorage` (`libs/core/storage.py`) écrit dans `DCIM/tmp`
  pendant la session, puis déplace tout dans `DCIM/save/<AAAAMMJJ_HHMMSS>/`.
- État de la borne : `libs/health.py`, sans Kivy. Ses `check_*` reçoivent des
  valeurs simples (ce que `describe()` renvoie pour une caméra ou une file
  CUPS) et rendent des faits, clés de traduction sous `service.facts.*`.
  Ses sondes servent aussi à `tools/doctor.py`. Ajouter un fait : la clé dans
  `health.py`, ses mots dans les deux locales, `test/test_health.py` vérifie
  qu'il n'en manque pas. Un `check_*` nomme aussi les remèdes de sa ligne
  (`row.offer('retry_printer')`) : ajouter un bouton, c'est une clé là, son
  libellé sous `service.actions`, sa place dans `ROW_ACTIONS` et sa méthode
  dans `ServiceScreen`.
- Journal : `libs/problem_log.py` garde en mémoire les derniers avertissements
  et erreurs avec leur heure (le fichier de Kivy n'en porte pas), pour le
  bouton Journal de l'écran de service.
- Hôte : `libs/system_control.py` règle l'horloge (`timedatectl`), éteint et
  redémarre (`systemctl`), autorisé par la règle polkit qu'écrit `install.sh`
  (`setup/templates/49-photobooth-service.rules.tmpl`).
- Templates : JSON dans `templates/`, validés par `libs/template_schema.py`,
  assemblés par `TemplateCollage` (`libs/template_collage.py`). La page et la
  découpe viennent du PPD de l'imprimante (`libs/print_sizes.py`).
- Web (`libs/webserver/`) : `server.py` (Flask, watchdog, authentification
  admin), puis un blueprint par zone : `gallery.py` (invités), `admin.py`,
  `api.py` (JSON de l'admin et de l'éditeur de templates), `remote.py`
  (téléphone comme appareil photo). Tout chemin venu du réseau passe par
  `paths.py`. Les pages Jinja sont dans `web/`.
- Textes : `locales/en.json` et `locales/fr.json`, lus par `i18n.t('clé.pointée')`
  côté borne comme côté web.
- Délais réglables : `libs/timings.py`. Dans un écran, utiliser `Timing('nom')`
  plutôt qu'une constante, sinon la valeur de `config.ini` est ignorée.

### Ajouter un réglage à config.ini
Le commit e7be01f sert d'exemple :
1. `config.ini.example` : l'option et son commentaire, dans sa section ;
2. `libs/config.py` : un `get_<option>()` avec valeur de repli et bornes ;
3. `libs/webserver/config_form.py` : un champ dans `CONFIG_FORM_SECTIONS`,
   avec le même `default` ;
4. `locales/en.json` et `locales/fr.json` : `label` et `help` sous
   `web.config.<Section>.<OPTION>` ;
5. `photoboothapp.py` : lire la valeur et la transmettre ;
6. `test/test_config.py`. `test/test_config_form.py` vérifie déjà la
   cohérence des défauts, des traductions et de l'exemple.
7. Pour le proposer aussi sur la borne : sa clé dans `CATEGORIES` de
   `libs/booth_settings.py` (un interrupteur, un nombre ou un choix, jamais un
   texte), `label` et `hint` sous `service.settings.fields.<Section>.<OPTION>`.
   `test/test_booth_settings.py` vérifie qu'ils existent.

### Tests et outils
- `python -m pytest test/` tourne sans matériel. Les écrans Kivy ont besoin
  d'un affichage (`xvfb-run -a` sur un Linux sans écran).
- `test/test_screen_conventions.py` interdit `Window.height * 0.0x` et
  `MouseMotionEvent` dans les écrans.
- `tools/` : doctor, splash de démarrage, calibration du zoom ;
  `tools/manual/` : vérifications à lancer à la main sur la borne.

### Installation sur le Pi
`install.sh` s'appuie sur `setup/lib.sh` (blocs gérés, relançable sans
risque) et enregistre ses réponses dans `setup/booth.conf`. Les gabarits
systemd, udev, PAM et NetworkManager sont dans `setup/templates/`. Pour
vérifier une installation : `setup/doctor.sh`. Voir INSTALLATION.md.
