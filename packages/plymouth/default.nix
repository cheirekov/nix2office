{ pkgs }:
pkgs.runCommand "nix2office-plymouth"
  {
    nativeBuildInputs = [ pkgs.imagemagick ];
  }
  ''
    dir="$out/share/plymouth/themes/nix2office"
    mkdir -p "$dir"
    cd "$dir"
    cat > nix2office.plymouth <<EOF
    [Plymouth Theme]
    Name=Родопи
    Description=Nix2office
    ModuleName=script

    [script]
    ImageDir=$dir
    ScriptFile=$dir/nix2office.script
    EOF
    cp ${./nix2office.script} nix2office.script

    # Render the Bulgarian caption once, independently of the initrd font backend.
    fonts=${pkgs.dejavu_fonts}/share/fonts/truetype
    magick ${./rodopi.png} -resize 1280x720! -gravity north -fill white \
      -font "$fonts/DejaVuSans-Bold.ttf" -pointsize 53 -annotate +0+484 nix2office \
      -font "$fonts/DejaVuSans.ttf" -pointsize 23 -annotate +0+556 'Зареждане…' \
      -strip PNG24:rodopi.png
    magick -background none -fill '#abe7ff' -font "$fonts/DejaVuSans.ttf" \
      -pointsize 16 label:◆ -trim +repage PNG32:diamond.png
    magick -background none -fill '#ffdf96' -font "$fonts/DejaVuSans.ttf" \
      -pointsize 17 label:✦ -trim +repage PNG32:star.png
  ''
