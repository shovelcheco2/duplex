# ML Kit finds its components by name from the manifest and builds them by reflection.
-keep class * implements com.google.firebase.components.ComponentRegistrar { <init>(); }
