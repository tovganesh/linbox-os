/* Linbox OS installer slideshow (first pass), shown while Calamares installs.
 * Uses the Calamares slideshow API version 2 (onActivate / onLeave). */
import QtQuick 2.0;
import calamares.slideshow 1.0;

Presentation
{
    id: presentation

    Timer {
        interval: 10000
        running: presentation.activatedInCalamares
        repeat: true
        onTriggered: presentation.goToNextSlide()
    }

    Slide {
        centeredText: qsTr("Linbox OS: a Debian 13 workstation for developers,<br/>"
                           + "on KDE Plasma 6 with Wayland.")
    }
    Slide {
        centeredText: qsTr("Run <b>linbox doctor</b> in a terminal to check the system:<br/>"
                           + "updates, disk, memory, Secure Boot and the Linbox repository.")
    }
    Slide {
        centeredText: qsTr("Updates come from Debian and from apt.linbox.in,<br/>"
                           + "both signed. Your files in your home folder are never touched by updates.")
    }

    function onActivate() { presentation.currentSlide = 0; }
    function onLeave() { }
}
